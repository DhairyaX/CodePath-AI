"""Dependency-aware RAG, execution path explanation, and developer onboarding service."""

from collections import deque
from datetime import datetime, timezone
import json
from pathlib import Path, PurePosixPath
from typing import Any

from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types
from pydantic import ValidationError

from app.core.config import Settings
from app.core.exceptions import (
    EmbeddingConfigurationError,
    GenerationAPIError,
    GenerationRateLimitError,
    InvalidRepositoryIdError,
)
from app.core.logging import get_logger
from app.schemas.graph import GraphNode, RepositoryGraphResponse
from app.schemas.rag import (
    AskRepositoryResponse,
    CodeCitation,
    ExplainPathResponse,
    OnboardingHubModule,
    OnboardingResponse,
    PathStepSnippet,
    StructuralContext,
    StructuralContextEdge,
    StructuralContextNode,
)
from app.services.ast_service import ASTAnalysisService
from app.services.graph_service import GraphService, reconstruct_networkx_views
from app.services.inventory_service import (
    RepositoryInventoryService,
    validate_repository_id,
)
from app.services.search_service import SemanticSearchService

logger = get_logger(__name__)

_MAX_CONTEXT_NODES = 28
_MAX_CONTEXT_EDGES = 48
_MAX_ARCH_EDGES = 22


def _sanitize_mermaid_label(text: str, *, max_len: int = 48) -> str:
    """Sanitize Python identifiers and file paths for safe Mermaid node/edge labels."""
    cleaned = (
        text.replace('"', "'")
        .replace("`", "'")
        .replace("<", "(")
        .replace(">", ")")
        .replace("\n", " ")
        .replace("\r", " ")
        .strip()
    )
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 3] + "..."
    return cleaned


def _build_subgraph_mermaid(
    nodes: list[StructuralContextNode],
    edges: list[StructuralContextEdge],
) -> str:
    """Build a valid Mermaid.js graph TD flowchart from structural context nodes and edges."""
    if not nodes:
        return 'graph TD\n    empty["No structural subgraph nodes available"]'

    id_map: dict[str, str] = {node.id: f"n{idx}" for idx, node in enumerate(nodes)}
    lines = ["graph TD"]

    for node in nodes:
        mid = id_map[node.id]
        short_file = PurePosixPath(node.file_path).name
        label = _sanitize_mermaid_label(f"{node.name} ({short_file})")
        if node.node_type == "class":
            lines.append(f'    {mid}["class: {label}"]')
        elif node.node_type == "module":
            lines.append(f'    {mid}["module: {label}"]')
        else:
            lines.append(f'    {mid}["{label}"]')

    for edge in edges:
        src = id_map.get(edge.source)
        dst = id_map.get(edge.target)
        if not src or not dst:
            continue
        etype = _sanitize_mermaid_label(edge.edge_type, max_len=16)
        if edge.edge_type == "imports":
            lines.append(f'    {src} -.->|"{etype}"| {dst}')
        else:
            lines.append(f'    {src} -->|"{etype}"| {dst}')

    seed_ids = [id_map[n.id] for n in nodes if n.is_seed]
    if seed_ids:
        lines.append("    classDef seedNode fill:#312e81,stroke:#6366f1,stroke-width:2px,color:#eef2ff;")
        lines.append(f"    class {','.join(seed_ids)} seedNode;")

    return "\n".join(lines)


def _build_path_mermaid(steps: list[PathStepSnippet], *, path_exists: bool) -> str:
    """Build a linear Mermaid.js diagram depicting a call path trace."""
    if not path_exists or not steps:
        return 'graph TD\n    none["No structural call path found"]'

    lines = ["graph TD"]
    for idx, step in enumerate(steps):
        short_file = PurePosixPath(step.file_path).name
        loc = f":{step.start_line}" if step.start_line else ""
        label = _sanitize_mermaid_label(f"{step.name} ({short_file}{loc})")
        lines.append(f'    s{idx}["{label}"]')

    for idx in range(len(steps) - 1):
        lines.append(f'    s{idx} -->|"calls"| s{idx + 1}')

    lines.append("    classDef pathNode fill:#0f172a,stroke:#22d3ee,stroke-width:2px,color:#ecfeff;")
    lines.append(f"    class {','.join(f's{i}' for i in range(len(steps)))} pathNode;")
    return "\n".join(lines)


def _build_architecture_mermaid(graph_report: RepositoryGraphResponse) -> str:
    """Build a readable high-level module architecture diagram from top import edges."""
    import_edges = [e for e in graph_report.edges if e.edge_type == "imports"]
    nodes_by_id = {n.id: n for n in graph_report.nodes if n.node_type == "module"}

    if not import_edges:
        module_nodes = list(nodes_by_id.values())[:12]
        if not module_nodes:
            return 'graph TD\n    empty["No module architecture data available"]'
        lines = ["graph TD"]
        for idx, mod in enumerate(module_nodes):
            label = _sanitize_mermaid_label(mod.file_path)
            lines.append(f'    m{idx}["{label}"]')
        return "\n".join(lines)

    # Prioritize edges connected to high-degree hub modules
    degree_score: dict[str, int] = {}
    for e in import_edges:
        degree_score[e.source] = degree_score.get(e.source, 0) + 1
        degree_score[e.target] = degree_score.get(e.target, 0) + 1

    ranked_edges = sorted(
        import_edges,
        key=lambda e: (-(degree_score.get(e.source, 0) + degree_score.get(e.target, 0)), e.source, e.target),
    )[:_MAX_ARCH_EDGES]

    used_node_ids: list[str] = []
    for e in ranked_edges:
        if e.source not in used_node_ids:
            used_node_ids.append(e.source)
        if e.target not in used_node_ids:
            used_node_ids.append(e.target)

    id_map = {nid: f"m{idx}" for idx, nid in enumerate(used_node_ids)}
    lines = ["graph TD"]
    for nid in used_node_ids:
        node = nodes_by_id.get(nid)
        label = _sanitize_mermaid_label(node.file_path if node else nid.removeprefix("module:"))
        lines.append(f'    {id_map[nid]}["{label}"]')

    for e in ranked_edges:
        lines.append(f'    {id_map[e.source]} -->|"imports"| {id_map[e.target]}')

    return "\n".join(lines)


def _is_rate_limit_error(exc: Exception) -> bool:
    status_code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if status_code == 429:
        return True
    msg = str(exc).lower()
    return "429" in msg or "rate limit" in msg or "resource_exhausted" in msg or "quota" in msg


def _is_auth_error(exc: Exception) -> bool:
    status_code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if status_code in (401, 403):
        return True
    msg = str(exc).lower()
    return "api key" in msg or "permission_denied" in msg or "unauthenticated" in msg


class RAGService:
    """Combines vector search, NetworkX structural expansion, and Gemini 2.5 Flash explanations."""

    ONBOARDING_FILENAME = "onboarding.json"
    SOURCE_DIRNAME = "source"

    def __init__(
        self,
        settings: Settings,
        *,
        inventory_service: RepositoryInventoryService | None = None,
        ast_service: ASTAnalysisService | None = None,
        graph_service: GraphService | None = None,
        search_service: SemanticSearchService | None = None,
        genai_client: Any | None = None,
    ) -> None:
        self._settings = settings
        self._inventory_service = inventory_service or RepositoryInventoryService(settings=settings)
        self._ast_service = ast_service or ASTAnalysisService(
            settings=settings, inventory_service=self._inventory_service
        )
        self._graph_service = graph_service or GraphService(
            settings=settings, ast_service=self._ast_service
        )
        self._search_service = search_service or SemanticSearchService(
            settings=settings, inventory_service=self._inventory_service
        )
        self._genai_client = genai_client

    def _get_workspace_dir(self, repository_id: str) -> Path:
        validated_id = validate_repository_id(repository_id)
        storage_dir = self._settings.get_storage_dir()
        workspace_dir = (storage_dir / validated_id).resolve()
        if not workspace_dir.is_relative_to(storage_dir):
            raise InvalidRepositoryIdError("Invalid repository workspace path.")
        return workspace_dir

    def _get_genai_client(self) -> Any:
        if self._genai_client is not None:
            return self._genai_client
        if (
            self._settings.GEMINI_API_KEY is None
            or not self._settings.GEMINI_API_KEY.get_secret_value().strip()
        ):
            raise EmbeddingConfigurationError(
                "GEMINI_API_KEY is not configured. Set GEMINI_API_KEY in backend/.env to generate explanations."
            )
        api_key = self._settings.GEMINI_API_KEY.get_secret_value().strip()
        self._genai_client = genai.Client(api_key=api_key)
        return self._genai_client

    def _generate_markdown(self, *, system_instruction: str, prompt: str) -> str:
        """Invoke Gemini generation model (with fallback if deprecated) for grounded Markdown."""
        client = self._get_genai_client()
        configured_model = self._settings.GEMINI_GENERATION_MODEL
        candidates = [configured_model]
        for fallback in ("gemini-3.5-flash", "gemini-3.5-flash-lite"):
            if fallback not in candidates:
                candidates.append(fallback)

        last_exc: Exception | None = None
        for idx, model in enumerate(candidates):
            try:
                response = client.models.generate_content(
                    model=model,
                    contents=prompt,
                    config=genai_types.GenerateContentConfig(
                        system_instruction=system_instruction,
                        temperature=0.2,
                    ),
                )
                text = getattr(response, "text", None)
                if not text or not str(text).strip():
                    raise GenerationAPIError("Gemini returned an empty explanation response.")
                return str(text).strip()
            except (EmbeddingConfigurationError, GenerationAPIError, GenerationRateLimitError):
                raise
            except (genai_errors.APIError, Exception) as exc:
                last_exc = exc
                if _is_auth_error(exc):
                    raise EmbeddingConfigurationError(
                        "Gemini API authentication failed. Verify GEMINI_API_KEY."
                    ) from exc
                if _is_rate_limit_error(exc):
                    raise GenerationRateLimitError(
                        "Gemini generation rate limit exceeded. Please retry shortly."
                    ) from exc

                status_code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
                if (status_code == 404 or "404" in str(exc) or "NOT_FOUND" in str(exc)) and idx + 1 < len(candidates):
                    logger.warning(
                        "Model '%s' unavailable (404); falling back to '%s'",
                        model,
                        candidates[idx + 1],
                    )
                    continue

                logger.error("Gemini generation error: %s", type(exc).__name__)
                raise GenerationAPIError(
                    f"Gemini explanation generation failed: {type(exc).__name__}"
                ) from exc

        raise GenerationAPIError(
            f"Gemini explanation generation failed: {type(last_exc).__name__}"
        )

    @staticmethod
    def _map_citations_to_graph_nodes(
        citations: list[CodeCitation],
        graph_report: RepositoryGraphResponse,
    ) -> list[str]:
        """Map retrieved code chunks onto their corresponding graph node IDs."""
        by_file_qname: dict[tuple[str, str, str], str] = {}
        by_file_name: dict[tuple[str, str, str], str] = {}
        module_by_file: dict[str, str] = {}

        for node in graph_report.nodes:
            by_file_qname[(node.file_path, node.qualified_name, node.node_type)] = node.id
            by_file_name[(node.file_path, node.name, node.node_type)] = node.id
            if node.node_type == "module":
                module_by_file[node.file_path] = node.id

        seed_ids: list[str] = []
        for cit in citations:
            norm_type = "function" if cit.chunk_type == "async_function" else cit.chunk_type
            matched = (
                by_file_qname.get((cit.file_path, cit.qualified_name, norm_type))
                or by_file_name.get((cit.file_path, cit.symbol_name, norm_type))
                or module_by_file.get(cit.file_path)
            )
            if matched and matched not in seed_ids:
                seed_ids.append(matched)
        return seed_ids

    @staticmethod
    def _expand_bfs_context(
        seed_ids: list[str],
        graph_report: RepositoryGraphResponse,
        *,
        max_depth: int = 2,
    ) -> StructuralContext:
        """Expand depth 1-2 BFS neighborhood across calls, imports, inherits, and contains."""
        if not seed_ids:
            return StructuralContext()

        nodes_by_id = {n.id: n for n in graph_report.nodes}
        unified = reconstruct_networkx_views(graph_report)["unified"]

        visited: list[str] = []
        seen: set[str] = set()
        queue: deque[tuple[str, int]] = deque()
        for sid in seed_ids:
            if sid in nodes_by_id and sid not in seen:
                seen.add(sid)
                queue.append((sid, 0))

        while queue and len(visited) < _MAX_CONTEXT_NODES:
            curr, depth = queue.popleft()
            visited.append(curr)
            if depth >= max_depth or curr not in unified:
                continue

            neighbors = list(unified.successors(curr)) + list(unified.predecessors(curr))
            for nb in neighbors:
                if nb not in seen and nb in nodes_by_id:
                    seen.add(nb)
                    queue.append((nb, depth + 1))
                    if len(seen) >= _MAX_CONTEXT_NODES:
                        break

        visited_set = set(visited)
        seed_set = set(seed_ids)

        ctx_nodes = [
            StructuralContextNode(
                id=nodes_by_id[nid].id,
                name=nodes_by_id[nid].name,
                node_type=nodes_by_id[nid].node_type,
                file_path=nodes_by_id[nid].file_path,
                qualified_name=nodes_by_id[nid].qualified_name,
                is_seed=(nid in seed_set),
            )
            for nid in visited
            if nid in nodes_by_id
        ]

        ctx_edges: list[StructuralContextEdge] = []
        for edge in graph_report.edges:
            if edge.source in visited_set and edge.target in visited_set:
                ctx_edges.append(
                    StructuralContextEdge(
                        source=edge.source,
                        target=edge.target,
                        edge_type=edge.edge_type,
                        line_number=edge.line_number,
                    )
                )
                if len(ctx_edges) >= _MAX_CONTEXT_EDGES:
                    break

        return StructuralContext(nodes=ctx_nodes, edges=ctx_edges)

    def ask_repository(
        self, repository_id: str, *, question: str, top_k: int = 5
    ) -> AskRepositoryResponse:
        """Answer a codebase question using Vector Search + NetworkX BFS + Gemini 2.5 Flash."""
        inventory = self._inventory_service.get_repository_inventory(repository_id)
        graph_report = self._graph_service.get_graph(inventory.repository.id)
        search_res = self._search_service.search(
            inventory.repository.id, query=question, top_k=top_k
        )

        citations = [
            CodeCitation(
                chunk_id=r.chunk_id,
                file_path=r.file_path,
                chunk_type=r.chunk_type,
                symbol_name=r.symbol_name,
                qualified_name=r.qualified_name,
                start_line=r.start_line,
                end_line=r.end_line,
                code=r.code,
                docstring=r.docstring,
                similarity_score=r.similarity_score,
            )
            for r in search_res.results
        ]

        if not citations:
            return AskRepositoryResponse(
                repository_id=inventory.repository.id,
                question=question,
                answer=(
                    "No matching code chunks were retrieved from the vector index for this question. "
                    "Ensure semantic indexing has completed for this repository or try rephrasing your query."
                ),
                citations=[],
                structural_context=StructuralContext(),
                mermaid_diagram='graph TD\n    empty["No matching chunks retrieved"]',
            )

        seed_ids = self._map_citations_to_graph_nodes(citations, graph_report)
        structural_context = self._expand_bfs_context(seed_ids, graph_report, max_depth=2)
        mermaid_diagram = _build_subgraph_mermaid(
            structural_context.nodes, structural_context.edges
        )

        # Format grounded context for Gemini
        snippet_blocks = []
        for idx, c in enumerate(citations, start=1):
            snippet_blocks.append(
                f"### Snippet {idx}: `{c.qualified_name}` ({c.chunk_type})\n"
                f"- File: `{c.file_path}` (lines {c.start_line}-{c.end_line})\n"
                f"- Similarity Score: {c.similarity_score:.4f}\n"
                f"```python\n{c.code}\n```"
            )

        edge_lines = [
            f"- `{e.source}` --[{e.edge_type}]--> `{e.target}`"
            + (f" (line {e.line_number})" if e.line_number else "")
            for e in structural_context.edges
        ]

        system_instruction = (
            "You are CodePath AI, a senior Python software architect explaining a codebase to a developer. "
            "Strict grounding rules:\n"
            "1. Base every claim strictly on the provided source code snippets and NetworkX dependency graph edges.\n"
            "2. Always cite exact file paths and line ranges (e.g., `src/auth.py:15-42`) for every function/class mentioned.\n"
            "3. Explain both what the code does semantically AND how control/dependencies flow through the graph.\n"
            "4. If something is not visible in the provided snippets or graph edges, explicitly state that instead of guessing."
        )
        prompt = (
            f"Repository: {inventory.repository.owner}/{inventory.repository.name} ({inventory.repository.url})\n\n"
            f"Developer Question:\n{question}\n\n"
            f"Retrieved Source Code Snippets:\n" + "\n\n".join(snippet_blocks) + "\n\n"
            f"Structural Dependency & Call Graph Context (BFS neighborhood):\n"
            + ("\n".join(edge_lines) if edge_lines else "- No direct resolved edges around retrieved symbols.")
        )

        answer = self._generate_markdown(system_instruction=system_instruction, prompt=prompt)
        return AskRepositoryResponse(
            repository_id=inventory.repository.id,
            question=question,
            answer=answer,
            citations=citations,
            structural_context=structural_context,
            mermaid_diagram=mermaid_diagram,
        )

    def _read_node_snippet(self, repository_id: str, node: GraphNode) -> str:
        """Read exact lines for a graph node from local source or fallback cleanly."""
        if node.start_line and node.end_line:
            workspace_dir = self._get_workspace_dir(repository_id)
            source_file = (workspace_dir / self.SOURCE_DIRNAME / Path(*PurePosixPath(node.file_path).parts)).resolve()
            source_root = (workspace_dir / self.SOURCE_DIRNAME).resolve()
            if source_file.is_relative_to(source_root) and source_file.is_file():
                try:
                    lines = source_file.read_text(encoding="utf-8", errors="replace").splitlines()
                    start_idx = max(node.start_line - 1, 0)
                    end_idx = min(node.end_line, len(lines))
                    return "\n".join(lines[start_idx:end_idx])
                except OSError:
                    pass
        if node.docstring:
            return f'"""{node.docstring}"""'
        return f"# {node.node_type}: {node.qualified_name} ({node.file_path}:{node.start_line or '?'})"

    def explain_path(
        self, repository_id: str, *, source: str, target: str
    ) -> ExplainPathResponse:
        """Trace shortest structural call path and generate a step-by-step Gemini trace."""
        sp = self._graph_service.find_shortest_path(
            repository_id, source=source, target=target
        )
        if not sp.path_exists:
            return ExplainPathResponse(
                repository_id=sp.repository_id,
                source=source,
                target=target,
                path_exists=False,
                length=0,
                path=[],
                steps=[],
                explanation=(
                    f"No static structural call path was found from `{source}` to `{target}` "
                    "in the resolved function call graph."
                ),
                mermaid_diagram=_build_path_mermaid([], path_exists=False),
            )

        steps: list[PathStepSnippet] = []
        for node in sp.nodes:
            code = self._read_node_snippet(sp.repository_id, node)
            steps.append(
                PathStepSnippet(
                    node_id=node.id,
                    name=node.name,
                    node_type=node.node_type,
                    file_path=node.file_path,
                    qualified_name=node.qualified_name,
                    start_line=node.start_line,
                    end_line=node.end_line,
                    code=code,
                )
            )

        mermaid_diagram = _build_path_mermaid(steps, path_exists=True)

        hop_blocks = []
        for idx, step in enumerate(steps, start=1):
            loc = f"{step.start_line}-{step.end_line}" if step.start_line and step.end_line else "?"
            hop_blocks.append(
                f"### Step {idx}: `{step.qualified_name}`\n"
                f"- Node ID: `{step.node_id}`\n"
                f"- File: `{step.file_path}` (lines {loc})\n"
                f"```python\n{step.code}\n```"
            )

        system_instruction = (
            "You are CodePath AI explaining a static execution call chain in a Python repository. "
            "Walk through each hop in exact order, citing exact file paths and line numbers, explaining "
            "what data or control passes from one function/method to the next. Do not invent unseen steps."
        )
        prompt = (
            f"Structural Call Path ({sp.length} hops): {' -> '.join(sp.path)}\n\n"
            + "\n\n".join(hop_blocks)
        )
        explanation = self._generate_markdown(system_instruction=system_instruction, prompt=prompt)

        return ExplainPathResponse(
            repository_id=sp.repository_id,
            source=source,
            target=target,
            path_exists=True,
            length=sp.length,
            path=sp.path,
            steps=steps,
            explanation=explanation,
            mermaid_diagram=mermaid_diagram,
        )

    def generate_onboarding(
        self, repository_id: str, *, refresh: bool = False
    ) -> OnboardingResponse:
        """Generate or return a cached Developer Onboarding Guide grounded in AST + Graph data."""
        inventory = self._inventory_service.get_repository_inventory(repository_id)
        workspace_dir = self._get_workspace_dir(inventory.repository.id)
        cache_path = workspace_dir / self.ONBOARDING_FILENAME

        if not refresh and cache_path.is_file():
            try:
                return OnboardingResponse.model_validate_json(
                    cache_path.read_text(encoding="utf-8")
                )
            except (OSError, json.JSONDecodeError, ValidationError):
                pass

        ast_report = self._ast_service.get_repository_analysis(inventory.repository.id)
        graph_report = self._graph_service.get_graph(inventory.repository.id)
        cycles = self._graph_service.detect_cycles(inventory.repository.id)

        mod_by_path = {m.file_path: m for m in ast_report.modules}
        in_deg = {m.node_id: m.value for m in graph_report.insights.most_depended_on_modules}
        out_deg = {m.node_id: m.value for m in graph_report.insights.modules_with_most_dependencies}

        key_modules: list[OnboardingHubModule] = []
        seen_paths: set[str] = set()
        for metric in (
            graph_report.insights.most_depended_on_modules[:6]
            + graph_report.insights.modules_with_most_dependencies[:4]
        ):
            if metric.file_path in seen_paths:
                continue
            seen_paths.add(metric.file_path)
            mod = mod_by_path.get(metric.file_path)
            nid = f"module:{metric.file_path}"
            key_modules.append(
                OnboardingHubModule(
                    file_path=metric.file_path,
                    module_name=mod.module_name if mod else metric.file_path,
                    incoming_imports=in_deg.get(nid, 0),
                    outgoing_imports=out_deg.get(nid, 0),
                    docstring=mod.docstring if mod else None,
                )
            )

        if not key_modules:
            for mod in ast_report.modules[:8]:
                key_modules.append(
                    OnboardingHubModule(
                        file_path=mod.file_path,
                        module_name=mod.module_name,
                        incoming_imports=0,
                        outgoing_imports=0,
                        docstring=mod.docstring,
                    )
                )

        mermaid_diagram = _build_architecture_mermaid(graph_report)

        module_summaries = []
        for mod in ast_report.modules[:30]:
            fn_names = [f.name for f in mod.functions[:8]]
            cls_names = [c.name for c in mod.classes[:8]]
            module_summaries.append(
                f"- `{mod.file_path}` (module `{mod.module_name}`): "
                f"docstring={repr(mod.docstring[:120]) if mod.docstring else 'None'}, "
                f"classes={cls_names}, functions={fn_names}"
            )

        stats_summary = {
            "total_files": inventory.statistics.total_files,
            "python_files": inventory.statistics.python_files,
            "total_classes": ast_report.statistics.total_classes,
            "total_functions": ast_report.statistics.total_functions,
            "total_methods": ast_report.statistics.total_methods,
            "graph_nodes": graph_report.statistics.total_nodes,
            "graph_edges": graph_report.statistics.total_edges,
            "resolved_call_edges": graph_report.statistics.call_edges,
            "import_edges": graph_report.statistics.import_edges,
            "circular_dependencies": cycles.cycle_count,
        }

        top_hubs_text = "\n".join(
            f"- `{km.file_path}` (in={km.incoming_imports}, out={km.outgoing_imports}): {km.docstring or 'No docstring'}"
            for km in key_modules
        )
        top_calls_text = "\n".join(
            f"- `{m.name}` in `{m.file_path}` (called {m.value} times)"
            for m in graph_report.insights.most_called_functions[:8]
        )

        system_instruction = (
            "You are CodePath AI writing a crisp, authoritative Developer Onboarding Guide for a Python repository. "
            "Ground every statement strictly in the provided AST statistics, module summaries, and NetworkX graph hubs. "
            "Use clean Markdown headings: ## Overview, ## System Architecture, ## Key Entry Points, "
            "## Core Modules & Dependencies, and ## Recommended Reading Order."
        )
        prompt = (
            f"Repository: {inventory.repository.owner}/{inventory.repository.name} ({inventory.repository.url})\n"
            f"Default Branch: {inventory.repository.default_branch}\n\n"
            f"Repository Metrics:\n{json.dumps(stats_summary, indent=2)}\n\n"
            f"Most Depended-On / Hub Modules:\n{top_hubs_text or '- None'}\n\n"
            f"Most Called Functions/Methods:\n{top_calls_text or '- None'}\n\n"
            f"Circular Module Import Cycles Detected: {cycles.cycle_count}\n\n"
            f"Discovered Modules (sample up to 30):\n" + "\n".join(module_summaries)
        )

        guide_markdown = self._generate_markdown(system_instruction=system_instruction, prompt=prompt)

        onboarding = OnboardingResponse(
            repository_id=inventory.repository.id,
            repository_name=inventory.repository.name,
            owner=inventory.repository.owner,
            github_url=inventory.repository.url,
            generated_at=datetime.now(timezone.utc),
            guide_markdown=guide_markdown,
            mermaid_diagram=mermaid_diagram,
            key_modules=key_modules,
            statistics=stats_summary,
        )
        try:
            cache_path.write_text(onboarding.model_dump_json(indent=2), encoding="utf-8")
        except OSError:
            pass
        return onboarding
