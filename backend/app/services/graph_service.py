"""NetworkX dependency graph construction, persistence, and graph algorithm service."""

from collections import deque
from datetime import datetime, timezone
import json
from pathlib import Path, PurePosixPath
import re
from typing import Any, Literal

import networkx as nx
from pydantic import ValidationError

from app.core.config import Settings
from app.core.exceptions import (
    GraphCorruptedError,
    GraphNodeNotFoundError,
    GraphNotFoundError,
    InvalidGraphQueryError,
    InvalidRepositoryIdError,
)
from app.core.logging import get_logger
from app.schemas.ast_analysis import (
    ClassInfo,
    FunctionCallInfo,
    FunctionInfo,
    ImportInfo,
    MethodInfo,
    ModuleAnalysis,
    RepositoryAnalysisResponse,
    VariableAssignmentInfo,
)
from app.schemas.graph import (
    AmbiguousCallRecord,
    CircularDependenciesResponse,
    ConnectedComponentsSummary,
    DependencyInsights,
    EdgeType,
    GraphEdge,
    GraphGenerationResponse,
    GraphNode,
    GraphStatistics,
    GraphStatisticsResponse,
    GraphTraversalResponse,
    GraphViewsBundle,
    ModuleCycle,
    NodeRelationshipsResponse,
    RankedNodeMetric,
    RepositoryGraphResponse,
    SerializedGraphView,
    ShortestPathResponse,
    UnresolvedCallRecord,
    UnresolvedImportRecord,
    UnresolvedInheritanceRecord,
)
from app.services.ast_service import ASTAnalysisService
from app.services.inventory_service import validate_repository_id
from app.services.state_store_service import MongoStateStoreService

logger = get_logger(__name__)

_MAX_CYCLES_REPORTED = 500
_TOP_RANKED_LIMIT = 10
_VALID_EDGE_TYPES = frozenset({"imports", "calls", "contains", "inherits"})


def _module_node_id(file_path: str) -> str:
    return f"module:{file_path}"


def _local_qname(full_qname: str, module_name: str) -> str:
    prefix = f"{module_name}."
    if module_name and full_qname.startswith(prefix):
        return full_qname[len(prefix) :]
    return full_qname


def _function_node_id(file_path: str, local_qname: str) -> str:
    return f"function:{file_path}:{local_qname}"


def _class_node_id(file_path: str, local_qname: str) -> str:
    return f"class:{file_path}:{local_qname}"


def _method_node_id(file_path: str, local_qname: str) -> str:
    return f"method:{file_path}:{local_qname}"


def _strip_generic_subscript(expr: str) -> str:
    """Extract the base class reference before generic brackets (e.g. Base[T] -> Base)."""
    bracket_idx = expr.find("[")
    if bracket_idx != -1:
        return expr[:bracket_idx].strip()
    return expr.strip()


def _extract_union_type_names(annotation: str | None) -> list[str]:
    """Extract simple type identifiers from annotations like `A`, `A | B`, or `Union[A, B]`."""
    if not annotation:
        return []
    cleaned = annotation.strip()
    if cleaned.startswith("Optional[") and cleaned.endswith("]"):
        cleaned = cleaned[len("Optional[") : -1].strip()
    elif cleaned.startswith("Union[") and cleaned.endswith("]"):
        cleaned = cleaned[len("Union[") : -1].strip()
    parts = re.split(r"[|,]", cleaned)
    names: list[str] = []
    for part in parts:
        candidate = _strip_generic_subscript(part.strip())
        if candidate and candidate != "None" and re.match(r"^[A-Za-z_][A-Za-z0-9_.]*$", candidate):
            names.append(candidate)
    return names


class _RepositoryGraphBuilder:
    """Deterministic builder converting a Phase 2 AST report into typed NetworkX graphs."""

    def __init__(self, ast_report: RepositoryAnalysisResponse) -> None:
        self._ast = ast_report
        self.nodes_by_id: dict[str, GraphNode] = {}
        self._edges_by_key: dict[tuple[str, str, EdgeType], GraphEdge] = {}

        # Separate NetworkX views
        self.structure_graph = nx.DiGraph(view="repository_structure")
        self.module_graph = nx.DiGraph(view="module_dependency")
        self.call_graph = nx.DiGraph(view="function_call")
        self.inheritance_graph = nx.DiGraph(view="class_inheritance")
        self.unified_graph = nx.MultiDiGraph(view="unified")

        # Unresolved and ambiguous metadata
        self.unresolved_imports: list[UnresolvedImportRecord] = []
        self.unresolved_calls: list[UnresolvedCallRecord] = []
        self.ambiguous_calls: list[AmbiguousCallRecord] = []
        self.unresolved_inheritance: list[UnresolvedInheritanceRecord] = []

        # Lookup indexes built during node creation
        self._modules_by_path: dict[str, ModuleAnalysis] = {}
        self._dotted_to_paths: dict[str, list[str]] = {}

        self._qname_to_node_id: dict[tuple[str, str], str] = {}
        self._top_functions_by_file: dict[str, dict[str, str]] = {}
        self._top_classes_by_file: dict[str, dict[str, str]] = {}
        self._nested_functions_by_parent: dict[str, dict[str, str]] = {}
        self._methods_by_class: dict[str, dict[str, str]] = {}
        self._method_to_class: dict[str, str] = {}
        self._var_types_by_scope: dict[str, dict[str, list[str]]] = {}

        # Per-file resolved import symbol tables
        self._module_aliases_by_file: dict[str, dict[str, list[str]]] = {}
        self._imported_symbols_by_file: dict[str, dict[str, list[tuple[str, str]]]] = {}
        self._wildcard_imports_by_file: dict[str, list[str]] = {}

    def build(self) -> RepositoryGraphResponse:
        """Execute multi-stage graph construction and return full graph report."""
        self._index_modules()
        self._create_nodes_and_containment()
        self._resolve_imports()
        self._resolve_inheritance()
        self._resolve_calls()

        statistics = self._compute_statistics()
        insights = self._compute_insights()
        views = GraphViewsBundle(
            repository_structure=SerializedGraphView.model_validate(
                nx.node_link_data(self.structure_graph, edges="edges")
            ),
            module_dependency=SerializedGraphView.model_validate(
                nx.node_link_data(self.module_graph, edges="edges")
            ),
            function_call=SerializedGraphView.model_validate(
                nx.node_link_data(self.call_graph, edges="edges")
            ),
            class_inheritance=SerializedGraphView.model_validate(
                nx.node_link_data(self.inheritance_graph, edges="edges")
            ),
        )

        return RepositoryGraphResponse(
            repository_id=self._ast.repository_id,
            status="completed",
            generated_at=datetime.now(timezone.utc),
            statistics=statistics,
            insights=insights,
            nodes=list(self.nodes_by_id.values()),
            edges=list(self._edges_by_key.values()),
            views=views,
            unresolved_imports=self.unresolved_imports,
            unresolved_calls=self.unresolved_calls,
            ambiguous_calls=self.ambiguous_calls,
            unresolved_inheritance=self.unresolved_inheritance,
        )

    def _add_node(self, node: GraphNode) -> None:
        self.nodes_by_id[node.id] = node
        attrs = node.model_dump()
        self.unified_graph.add_node(node.id, **attrs)
        self.structure_graph.add_node(node.id, **attrs)
        if node.node_type == "module":
            self.module_graph.add_node(node.id, **attrs)
        elif node.node_type in {"function", "method"}:
            self.call_graph.add_node(node.id, **attrs)
        elif node.node_type == "class":
            self.inheritance_graph.add_node(node.id, **attrs)

    def _add_edge(self, edge: GraphEdge) -> None:
        key = (edge.source, edge.target, edge.edge_type)
        existing = self._edges_by_key.get(key)
        if existing is not None:
            # Merge line numbers deterministically without creating duplicate edges.
            if edge.line_number is not None:
                lines = existing.metadata.setdefault(
                    "line_numbers",
                    [existing.line_number] if existing.line_number is not None else [],
                )
                if edge.line_number not in lines:
                    lines.append(edge.line_number)
                    lines.sort()
                existing.metadata["occurrence_count"] = len(lines)
            return

        self._edges_by_key[key] = edge
        edge_attrs = edge.model_dump()
        self.unified_graph.add_edge(edge.source, edge.target, key=edge.edge_type, **edge_attrs)

        if edge.edge_type == "contains":
            self.structure_graph.add_edge(edge.source, edge.target, **edge_attrs)
        elif edge.edge_type == "imports":
            self.module_graph.add_edge(edge.source, edge.target, **edge_attrs)
        elif edge.edge_type == "calls":
            # Ensure module-level callers exist in call_graph when they invoke functions.
            for endpoint in (edge.source, edge.target):
                if endpoint not in self.call_graph and endpoint in self.nodes_by_id:
                    self.call_graph.add_node(endpoint, **self.nodes_by_id[endpoint].model_dump())
            self.call_graph.add_edge(edge.source, edge.target, **edge_attrs)
        elif edge.edge_type == "inherits":
            self.inheritance_graph.add_edge(edge.source, edge.target, **edge_attrs)

    def _index_modules(self) -> None:
        for mod in self._ast.modules:
            self._modules_by_path[mod.file_path] = mod
            self._dotted_to_paths.setdefault(mod.module_name, []).append(mod.file_path)

            # Support src-layout repositories (e.g. src/requests/api.py -> requests.api)
            if mod.file_path.startswith("src/") and mod.module_name.startswith("src."):
                stripped = mod.module_name[4:]
                if stripped:
                    self._dotted_to_paths.setdefault(stripped, []).append(mod.file_path)

    def _record_scope_vars(
        self,
        scope_id: str,
        assignments: list[VariableAssignmentInfo],
        param_annotations: list[tuple[str, str | None]] | None = None,
    ) -> None:
        scope_map = self._var_types_by_scope.setdefault(scope_id, {})
        if param_annotations:
            for pname, p_ann in param_annotations:
                candidates = _extract_union_type_names(p_ann)
                if candidates:
                    scope_map[pname] = candidates

        for assign in assignments:
            if "." in assign.name:
                continue
            candidates: list[str] = []
            if assign.annotation:
                candidates = _extract_union_type_names(assign.annotation)
            elif assign.value_type and assign.value_type.startswith("call:"):
                callee = _strip_generic_subscript(assign.value_type[len("call:") :])
                if callee:
                    candidates = [callee]
            if candidates:
                scope_map[assign.name] = candidates

    def _create_nodes_and_containment(self) -> None:
        for mod in self._ast.modules:
            mod_id = _module_node_id(mod.file_path)
            self._add_node(
                GraphNode(
                    id=mod_id,
                    name=PurePosixPath(mod.file_path).name,
                    node_type="module",
                    file_path=mod.file_path,
                    qualified_name=mod.module_name,
                    start_line=1 if mod.total_lines > 0 else None,
                    end_line=mod.total_lines if mod.total_lines > 0 else None,
                    docstring=mod.docstring,
                    metadata={
                        "analysis_status": mod.status,
                        "total_lines": mod.total_lines,
                        "non_empty_lines": mod.non_empty_lines,
                        "comment_lines": mod.comment_lines,
                    },
                )
            )
            self._top_functions_by_file[mod.file_path] = {}
            self._top_classes_by_file[mod.file_path] = {}
            self._record_scope_vars(mod_id, mod.assignments)

            # First create class nodes and method nodes
            for cls in mod.classes:
                self._register_class_node(mod, mod_id, cls)

            # Then create function nodes and module/function containment edges
            for fn in mod.functions:
                self._register_function_node(mod, mod_id, fn)

        # Link nested functions and nested classes after all nodes exist
        for mod in self._ast.modules:
            mod_id = _module_node_id(mod.file_path)
            for cls in mod.classes:
                cls_local = _local_qname(cls.qualified_name, mod.module_name)
                cls_id = _class_node_id(mod.file_path, cls_local)
                if cls.is_nested and cls.parent_class:
                    parent_id = self._qname_to_node_id.get((mod.file_path, cls.parent_class))
                    if parent_id:
                        self._add_edge(
                            GraphEdge(
                                source=parent_id,
                                target=cls_id,
                                edge_type="contains",
                                confidence="structural",
                                line_number=cls.start_line,
                                source_file=mod.file_path,
                            )
                        )
                        continue
                if not cls.is_nested:
                    self._add_edge(
                        GraphEdge(
                            source=mod_id,
                            target=cls_id,
                            edge_type="contains",
                            confidence="structural",
                            line_number=cls.start_line,
                            source_file=mod.file_path,
                        )
                    )

            for fn in mod.functions:
                fn_local = _local_qname(fn.qualified_name, mod.module_name)
                fn_id = _function_node_id(mod.file_path, fn_local)
                if fn.is_nested and fn.parent_function:
                    parent_id = self._qname_to_node_id.get((mod.file_path, fn.parent_function))
                    if parent_id:
                        self._nested_functions_by_parent.setdefault(parent_id, {})[fn.name] = fn_id
                        self._add_edge(
                            GraphEdge(
                                source=parent_id,
                                target=fn_id,
                                edge_type="contains",
                                confidence="structural",
                                line_number=fn.start_line,
                                source_file=mod.file_path,
                            )
                        )
                        continue
                self._add_edge(
                    GraphEdge(
                        source=mod_id,
                        target=fn_id,
                        edge_type="contains",
                        confidence="structural",
                        line_number=fn.start_line,
                        source_file=mod.file_path,
                    )
                )

    def _register_class_node(self, mod: ModuleAnalysis, mod_id: str, cls: ClassInfo) -> None:
        cls_local = _local_qname(cls.qualified_name, mod.module_name)
        cls_id = _class_node_id(mod.file_path, cls_local)
        self._qname_to_node_id[(mod.file_path, cls.qualified_name)] = cls_id

        if not cls.is_nested:
            self._top_classes_by_file[mod.file_path][cls.name] = cls_id

        self._add_node(
            GraphNode(
                id=cls_id,
                name=cls.name,
                node_type="class",
                file_path=mod.file_path,
                qualified_name=cls.qualified_name,
                start_line=cls.start_line,
                end_line=cls.end_line,
                docstring=cls.docstring,
                metadata={
                    "is_nested": cls.is_nested,
                    "base_classes": cls.base_classes,
                    "decorators": cls.decorators,
                    "method_count": len(cls.methods),
                },
            )
        )
        self._methods_by_class[cls_id] = {}
        self._record_scope_vars(cls_id, cls.assignments)

        for method in cls.methods:
            self._register_method_node(mod, cls_id, method)

    def _register_method_node(self, mod: ModuleAnalysis, cls_id: str, method: MethodInfo) -> None:
        method_local = _local_qname(method.qualified_name, mod.module_name)
        method_id = _method_node_id(mod.file_path, method_local)
        self._qname_to_node_id[(mod.file_path, method.qualified_name)] = method_id
        self._methods_by_class[cls_id][method.name] = method_id
        self._method_to_class[method_id] = cls_id

        self._add_node(
            GraphNode(
                id=method_id,
                name=method.name,
                node_type="method",
                file_path=mod.file_path,
                qualified_name=method.qualified_name,
                start_line=method.start_line,
                end_line=method.end_line,
                docstring=method.docstring,
                metadata={
                    "parent_class": cls_id,
                    "method_type": method.method_type,
                    "is_async": method.is_async,
                    "decorators": method.decorators,
                    "return_annotation": method.return_annotation,
                },
            )
        )
        self._add_edge(
            GraphEdge(
                source=cls_id,
                target=method_id,
                edge_type="contains",
                confidence="structural",
                line_number=method.start_line,
                source_file=mod.file_path,
            )
        )
        param_annotations = self._collect_param_annotations(method.parameters)
        self._record_scope_vars(method_id, method.assignments, param_annotations)

    def _register_function_node(self, mod: ModuleAnalysis, mod_id: str, fn: FunctionInfo) -> None:
        fn_local = _local_qname(fn.qualified_name, mod.module_name)
        fn_id = _function_node_id(mod.file_path, fn_local)
        self._qname_to_node_id[(mod.file_path, fn.qualified_name)] = fn_id

        if not fn.is_nested:
            self._top_functions_by_file[mod.file_path][fn.name] = fn_id

        self._add_node(
            GraphNode(
                id=fn_id,
                name=fn.name,
                node_type="function",
                file_path=mod.file_path,
                qualified_name=fn.qualified_name,
                start_line=fn.start_line,
                end_line=fn.end_line,
                docstring=fn.docstring,
                metadata={
                    "is_nested": fn.is_nested,
                    "function_type": fn.function_type,
                    "decorators": fn.decorators,
                    "return_annotation": fn.return_annotation,
                },
            )
        )
        param_annotations = self._collect_param_annotations(fn.parameters)
        self._record_scope_vars(fn_id, fn.assignments, param_annotations)

    @staticmethod
    def _collect_param_annotations(params: Any) -> list[tuple[str, str | None]]:
        items: list[tuple[str, str | None]] = []
        for p in params.positional_only:
            items.append((p.name, p.annotation))
        for p in params.positional:
            items.append((p.name, p.annotation))
        if params.var_positional:
            items.append((params.var_positional.name, params.var_positional.annotation))
        for p in params.keyword_only:
            items.append((p.name, p.annotation))
        if params.var_keyword:
            items.append((params.var_keyword.name, params.var_keyword.annotation))
        return items

    def _lookup_internal_module(self, dotted_name: str) -> str | None:
        """Resolve an exact dotted module name to a unique internal repository file path."""
        matches = self._dotted_to_paths.get(dotted_name)
        if matches and len(matches) == 1:
            return matches[0]
        return None

    def _resolve_relative_base(self, source_file: str, level: int) -> list[str] | None:
        """Compute the base package parts for a relative import of given level."""
        package_parts = list(PurePosixPath(source_file).parent.parts)
        up_levels = level - 1
        if up_levels > len(package_parts):
            return None
        return package_parts[: len(package_parts) - up_levels]

    def _resolve_imports(self) -> None:
        for mod in self._ast.modules:
            src_id = _module_node_id(mod.file_path)
            aliases = self._module_aliases_by_file.setdefault(mod.file_path, {})
            symbols = self._imported_symbols_by_file.setdefault(mod.file_path, {})
            wildcards = self._wildcard_imports_by_file.setdefault(mod.file_path, [])

            for imp in mod.imports:
                if imp.type == "import":
                    self._resolve_plain_import(mod.file_path, src_id, imp, aliases)
                else:
                    self._resolve_from_import(
                        mod.file_path, src_id, imp, aliases, symbols, wildcards
                    )

    def _resolve_plain_import(
        self,
        source_file: str,
        src_id: str,
        imp: ImportInfo,
        aliases: dict[str, list[str]],
    ) -> None:
        for item in imp.names:
            target_path = self._lookup_internal_module(item.name)
            if target_path is None:
                self.unresolved_imports.append(
                    UnresolvedImportRecord(
                        source_file=source_file,
                        source_node_id=src_id,
                        import_type="import",
                        module=item.name,
                        names=[item.name],
                        level=0,
                        line_number=imp.line_number,
                    )
                )
                continue

            if item.alias:
                aliases.setdefault(item.alias, [])
                if target_path not in aliases[item.alias]:
                    aliases[item.alias].append(target_path)
            else:
                aliases.setdefault(item.name, [])
                if target_path not in aliases[item.name]:
                    aliases[item.name].append(target_path)
                root_pkg = item.name.split(".")[0]
                root_path = self._lookup_internal_module(root_pkg)
                if root_path:
                    aliases.setdefault(root_pkg, [])
                    if root_path not in aliases[root_pkg]:
                        aliases[root_pkg].append(root_path)

            if target_path != source_file:
                self._add_edge(
                    GraphEdge(
                        source=src_id,
                        target=_module_node_id(target_path),
                        edge_type="imports",
                        confidence="resolved",
                        line_number=imp.line_number,
                        source_file=source_file,
                        metadata={
                            "import_type": "import",
                            "imported_names": [item.name],
                            "level": 0,
                        },
                    )
                )

    def _resolve_from_import(
        self,
        source_file: str,
        src_id: str,
        imp: ImportInfo,
        aliases: dict[str, list[str]],
        symbols: dict[str, list[tuple[str, str]]],
        wildcards: list[str],
    ) -> None:
        candidate_module_dotted: str | None = None
        base_parts: list[str] | None = None

        if imp.level > 0:
            base_parts = self._resolve_relative_base(source_file, imp.level)
            if base_parts is None:
                self.unresolved_imports.append(
                    UnresolvedImportRecord(
                        source_file=source_file,
                        source_node_id=src_id,
                        import_type="from_import",
                        module=imp.module,
                        names=[n.name for n in imp.names],
                        level=imp.level,
                        line_number=imp.line_number,
                        reason="relative_import_escapes_root",
                    )
                )
                return
            if imp.module:
                candidate_module_dotted = ".".join(base_parts + imp.module.split("."))
        else:
            candidate_module_dotted = imp.module

        base_target_path = (
            self._lookup_internal_module(candidate_module_dotted)
            if candidate_module_dotted
            else None
        )

        # Handle `src.` stripped relative roots if base_parts starts with `src`
        if base_target_path is None and imp.level == 0 and imp.module:
            base_target_path = self._lookup_internal_module(imp.module)

        resolved_any_for_stmt = False
        unresolved_names: list[str] = []

        for item in imp.names:
            local_name = item.alias or item.name

            # Case 1: `from pkg import submod` where `pkg.submod` is itself an internal module
            submod_dotted: str | None = None
            if item.name != "*":
                if candidate_module_dotted:
                    submod_dotted = f"{candidate_module_dotted}.{item.name}"
                elif base_parts is not None:
                    submod_dotted = ".".join(base_parts + [item.name])

            submod_path = self._lookup_internal_module(submod_dotted) if submod_dotted else None
            if submod_path is not None:
                resolved_any_for_stmt = True
                aliases.setdefault(local_name, [])
                if submod_path not in aliases[local_name]:
                    aliases[local_name].append(submod_path)
                if submod_path != source_file:
                    self._add_edge(
                        GraphEdge(
                            source=src_id,
                            target=_module_node_id(submod_path),
                            edge_type="imports",
                            confidence="resolved",
                            line_number=imp.line_number,
                            source_file=source_file,
                            metadata={
                                "import_type": "from_import",
                                "imported_names": [item.name],
                                "level": imp.level,
                            },
                        )
                    )
                continue

            # Case 2: `from mod import symbol` where `mod` is an internal module
            if base_target_path is not None:
                resolved_any_for_stmt = True
                if item.name == "*":
                    if base_target_path not in wildcards:
                        wildcards.append(base_target_path)
                else:
                    entry = (base_target_path, item.name)
                    symbols.setdefault(local_name, [])
                    if entry not in symbols[local_name]:
                        symbols[local_name].append(entry)

                if base_target_path != source_file:
                    self._add_edge(
                        GraphEdge(
                            source=src_id,
                            target=_module_node_id(base_target_path),
                            edge_type="imports",
                            confidence="resolved",
                            line_number=imp.line_number,
                            source_file=source_file,
                            metadata={
                                "import_type": "from_import",
                                "imported_names": [n.name for n in imp.names],
                                "level": imp.level,
                            },
                        )
                    )
            else:
                unresolved_names.append(item.name)

        if unresolved_names or not resolved_any_for_stmt:
            self.unresolved_imports.append(
                UnresolvedImportRecord(
                    source_file=source_file,
                    source_node_id=src_id,
                    import_type="from_import",
                    module=imp.module,
                    names=unresolved_names or [n.name for n in imp.names],
                    level=imp.level,
                    line_number=imp.line_number,
                )
            )

    def _resolve_symbol_to_class_ids(self, file_path: str, symbol_expr: str) -> list[str]:
        """Resolve a class reference expression inside file_path to internal class node IDs."""
        expr = _strip_generic_subscript(symbol_expr)
        if not expr:
            return []

        if "." not in expr:
            local_cls = self._top_classes_by_file.get(file_path, {}).get(expr)
            if local_cls:
                return [local_cls]

            imported = self._imported_symbols_by_file.get(file_path, {}).get(expr, [])
            matches: list[str] = []
            for target_file, orig_name in imported:
                cls_id = self._top_classes_by_file.get(target_file, {}).get(orig_name)
                if cls_id and cls_id not in matches:
                    matches.append(cls_id)
            if matches:
                return matches

            wildcard_matches: list[str] = []
            for target_file in self._wildcard_imports_by_file.get(file_path, []):
                cls_id = self._top_classes_by_file.get(target_file, {}).get(expr)
                if cls_id and cls_id not in wildcard_matches:
                    wildcard_matches.append(cls_id)
            return wildcard_matches

        # Dotted expression: e.g. models.BaseModel
        parts = expr.split(".")
        cls_name = parts[-1]
        mod_prefix = ".".join(parts[:-1])
        target_files = self._module_aliases_by_file.get(file_path, {}).get(mod_prefix, [])
        matches = []
        for tf in target_files:
            cls_id = self._top_classes_by_file.get(tf, {}).get(cls_name)
            if cls_id and cls_id not in matches:
                matches.append(cls_id)
        return matches

    def _resolve_inheritance(self) -> None:
        for mod in self._ast.modules:
            for cls in mod.classes:
                cls_local = _local_qname(cls.qualified_name, mod.module_name)
                cls_id = _class_node_id(mod.file_path, cls_local)

                for base_expr in cls.base_classes:
                    resolved_bases = self._resolve_symbol_to_class_ids(mod.file_path, base_expr)
                    if len(resolved_bases) == 1 and resolved_bases[0] != cls_id:
                        self._add_edge(
                            GraphEdge(
                                source=cls_id,
                                target=resolved_bases[0],
                                edge_type="inherits",
                                confidence="resolved",
                                line_number=cls.start_line,
                                source_file=mod.file_path,
                                metadata={"base_expression": base_expr},
                            )
                        )
                    else:
                        self.unresolved_inheritance.append(
                            UnresolvedInheritanceRecord(
                                source_file=mod.file_path,
                                class_node_id=cls_id,
                                base_expression=base_expr,
                                reason="ambiguous_base" if len(resolved_bases) > 1 else "external_or_unresolvable",
                            )
                        )

    def _get_ancestor_classes_bfs(self, class_id: str, *, include_self: bool) -> list[str]:
        """Traverse resolved inheritance ancestors in breadth-first order."""
        visited: list[str] = []
        seen: set[str] = set()
        queue: deque[str] = deque()

        if include_self:
            queue.append(class_id)
            seen.add(class_id)
        else:
            for parent_id in self.inheritance_graph.successors(class_id):
                if parent_id not in seen:
                    seen.add(parent_id)
                    queue.append(parent_id)

        while queue:
            current = queue.popleft()
            visited.append(current)
            for parent_id in self.inheritance_graph.successors(current):
                if parent_id not in seen:
                    seen.add(parent_id)
                    queue.append(parent_id)
        return visited

    def _lookup_method_in_hierarchy(
        self, class_id: str, method_name: str, *, include_self: bool
    ) -> list[str]:
        """Look up a method in a class or its resolved base-class hierarchy."""
        if include_self:
            own = self._methods_by_class.get(class_id, {}).get(method_name)
            if own:
                return [own]

        # Search parent classes level-by-level; stop at nearest inheritance depth where found.
        frontier = list(self.inheritance_graph.successors(class_id))
        seen: set[str] = {class_id}
        while frontier:
            next_frontier: list[str] = []
            matches_at_depth: list[str] = []
            for parent_id in frontier:
                if parent_id in seen:
                    continue
                seen.add(parent_id)
                m_id = self._methods_by_class.get(parent_id, {}).get(method_name)
                if m_id and m_id not in matches_at_depth:
                    matches_at_depth.append(m_id)
                next_frontier.extend(self.inheritance_graph.successors(parent_id))
            if matches_at_depth:
                return matches_at_depth
            frontier = next_frontier
        return []

    def _resolve_callable_in_module(self, file_path: str, symbol_name: str) -> list[str]:
        """Resolve a module-level function or class constructor `__init__` within file_path."""
        fn_id = self._top_functions_by_file.get(file_path, {}).get(symbol_name)
        if fn_id:
            return [fn_id]
        cls_id = self._top_classes_by_file.get(file_path, {}).get(symbol_name)
        if cls_id:
            init_id = self._methods_by_class.get(cls_id, {}).get("__init__")
            if init_id:
                return [init_id]
        return []

    def _resolve_single_call(
        self, mod: ModuleAnalysis, call: FunctionCallInfo
    ) -> tuple[Literal["resolved", "ambiguous", "unresolved"], list[str]]:
        """Attempt deterministic static resolution of a FunctionCallInfo."""
        if call.call_type == "dynamic_call" or not call.qualified_name:
            return "unresolved", []

        caller_id = (
            self._qname_to_node_id.get((mod.file_path, call.parent_function))
            if call.parent_function
            else _module_node_id(mod.file_path)
        )
        if caller_id is None:
            caller_id = _module_node_id(mod.file_path)

        # 1. `self.method()` / `cls.method()`
        if call.call_type == "self_method_call":
            class_id = self._method_to_class.get(caller_id)
            if not class_id:
                return "unresolved", []
            candidates = self._lookup_method_in_hierarchy(
                class_id, call.name, include_self=True
            )
            if len(candidates) == 1:
                return "resolved", candidates
            if len(candidates) > 1:
                return "ambiguous", candidates
            return "unresolved", []

        # 2. `super().method()`
        if call.call_type == "super_call":
            class_id = self._method_to_class.get(caller_id)
            if not class_id:
                return "unresolved", []
            candidates = self._lookup_method_in_hierarchy(
                class_id, call.name, include_self=False
            )
            if len(candidates) == 1:
                return "resolved", candidates
            if len(candidates) > 1:
                return "ambiguous", candidates
            return "unresolved", []

        # 3. Bare `func()` call
        if call.call_type == "function_call":
            name = call.name

            # 3a. Nested function inside caller
            nested = self._nested_functions_by_parent.get(caller_id, {}).get(name)
            if nested:
                return "resolved", [nested]

            # 3b. Local top-level function or class __init__ in current module
            local_targets = self._resolve_callable_in_module(mod.file_path, name)
            if len(local_targets) == 1:
                return "resolved", local_targets

            # 3c. Explicit `from ... import ...` symbols
            imported = self._imported_symbols_by_file.get(mod.file_path, {}).get(name, [])
            if imported:
                targets: list[str] = []
                for target_file, orig_name in imported:
                    for tid in self._resolve_callable_in_module(target_file, orig_name):
                        if tid not in targets:
                            targets.append(tid)
                if len(targets) == 1:
                    return "resolved", targets
                if len(targets) > 1:
                    return "ambiguous", targets
                return "unresolved", []

            # 3d. Wildcard imports (`from mod import *`)
            wc_targets: list[str] = []
            for target_file in self._wildcard_imports_by_file.get(mod.file_path, []):
                for tid in self._resolve_callable_in_module(target_file, name):
                    if tid not in wc_targets:
                        wc_targets.append(tid)
            if len(wc_targets) == 1:
                return "resolved", wc_targets
            if len(wc_targets) > 1:
                return "ambiguous", wc_targets

            return "unresolved", []

        # 4. Attribute call `obj.attr(...)` or `pkg.sub.func(...)`
        if call.call_type == "attribute_call":
            parts = call.qualified_name.split(".")
            attr_name = parts[-1]
            receiver = ".".join(parts[:-1])

            # 4a. Imported module alias (e.g. `utils.helper()` or `app.services.run()`)
            target_files = self._module_aliases_by_file.get(mod.file_path, {}).get(receiver, [])
            if target_files:
                targets: list[str] = []
                for tf in target_files:
                    for tid in self._resolve_callable_in_module(tf, attr_name):
                        if tid not in targets:
                            targets.append(tid)
                if len(targets) == 1:
                    return "resolved", targets
                if len(targets) > 1:
                    return "ambiguous", targets
                return "unresolved", []

            # 4b. Direct ClassName.method() call (static/classmethod)
            if "." not in receiver:
                direct_classes = self._resolve_symbol_to_class_ids(mod.file_path, receiver)
                if direct_classes:
                    method_targets: list[str] = []
                    for cid in direct_classes:
                        for mid in self._lookup_method_in_hierarchy(
                            cid, attr_name, include_self=True
                        ):
                            if mid not in method_targets:
                                method_targets.append(mid)
                    if len(method_targets) == 1:
                        return "resolved", method_targets
                    if len(method_targets) > 1:
                        return "ambiguous", method_targets

            # 4c. Typed variable / constructor-assigned receiver in lexical scope
            if "." not in receiver:
                type_names = self._var_types_by_scope.get(caller_id, {}).get(receiver)
                if not type_names:
                    type_names = self._var_types_by_scope.get(
                        _module_node_id(mod.file_path), {}
                    ).get(receiver)
                if type_names:
                    method_targets: list[str] = []
                    for type_expr in type_names:
                        for cid in self._resolve_symbol_to_class_ids(mod.file_path, type_expr):
                            for mid in self._lookup_method_in_hierarchy(
                                cid, attr_name, include_self=True
                            ):
                                if mid not in method_targets:
                                    method_targets.append(mid)
                    if len(method_targets) == 1:
                        return "resolved", method_targets
                    if len(method_targets) > 1:
                        return "ambiguous", method_targets

            return "unresolved", []

        return "unresolved", []

    def _resolve_calls(self) -> None:
        for mod in self._ast.modules:
            for call in mod.function_calls:
                caller_id = (
                    self._qname_to_node_id.get((mod.file_path, call.parent_function))
                    if call.parent_function
                    else _module_node_id(mod.file_path)
                )
                if caller_id is None:
                    caller_id = _module_node_id(mod.file_path)

                status, targets = self._resolve_single_call(mod, call)

                if status == "resolved" and targets:
                    target_id = targets[0]
                    self._add_edge(
                        GraphEdge(
                            source=caller_id,
                            target=target_id,
                            edge_type="calls",
                            confidence="resolved",
                            line_number=call.line_number,
                            source_file=mod.file_path,
                            metadata={
                                "call_expression": call.qualified_name or call.name,
                                "call_type": call.call_type,
                            },
                        )
                    )
                elif status == "ambiguous":
                    self.ambiguous_calls.append(
                        AmbiguousCallRecord(
                            source_file=mod.file_path,
                            source_node_id=caller_id,
                            call_name=call.name,
                            qualified_name=call.qualified_name,
                            call_type=call.call_type,
                            line_number=call.line_number,
                            candidate_targets=targets,
                        )
                    )
                else:
                    self.unresolved_calls.append(
                        UnresolvedCallRecord(
                            source_file=mod.file_path,
                            source_node_id=caller_id,
                            call_name=call.name,
                            qualified_name=call.qualified_name,
                            call_type=call.call_type,
                            line_number=call.line_number,
                        )
                    )

    def _compute_statistics(self) -> GraphStatistics:
        node_counts = {"module": 0, "function": 0, "class": 0, "method": 0}
        for node in self.nodes_by_id.values():
            node_counts[node.node_type] += 1

        edge_counts = {"imports": 0, "calls": 0, "inherits": 0, "contains": 0}
        for edge in self._edges_by_key.values():
            edge_counts[edge.edge_type] += 1

        return GraphStatistics(
            total_nodes=len(self.nodes_by_id),
            total_edges=len(self._edges_by_key),
            module_nodes=node_counts["module"],
            function_nodes=node_counts["function"],
            class_nodes=node_counts["class"],
            method_nodes=node_counts["method"],
            import_edges=edge_counts["imports"],
            call_edges=edge_counts["calls"],
            inheritance_edges=edge_counts["inherits"],
            containment_edges=edge_counts["contains"],
            resolved_imports=edge_counts["imports"],
            unresolved_imports=len(self.unresolved_imports),
            resolved_calls=edge_counts["calls"],
            unresolved_calls=len(self.unresolved_calls),
            ambiguous_calls=len(self.ambiguous_calls),
            resolved_inheritance=edge_counts["inherits"],
            unresolved_inheritance=len(self.unresolved_inheritance),
        )

    def _rank_nodes(
        self, pairs: list[tuple[str, int]], *, limit: int = _TOP_RANKED_LIMIT
    ) -> list[RankedNodeMetric]:
        filtered = [(nid, val) for nid, val in pairs if val > 0 and nid in self.nodes_by_id]
        filtered.sort(key=lambda item: (-item[1], item[0]))
        ranked: list[RankedNodeMetric] = []
        for nid, val in filtered[:limit]:
            node = self.nodes_by_id[nid]
            ranked.append(
                RankedNodeMetric(
                    node_id=nid,
                    name=node.name,
                    file_path=node.file_path,
                    node_type=node.node_type,
                    value=val,
                )
            )
        return ranked

    @staticmethod
    def _summarize_components(graph: nx.DiGraph) -> ConnectedComponentsSummary:
        if graph.number_of_nodes() == 0:
            return ConnectedComponentsSummary(
                interpretation="weakly_connected_components",
                component_count=0,
                components=[],
            )
        comps = [sorted(c) for c in nx.weakly_connected_components(graph)]
        comps.sort(key=lambda c: (-len(c), c[0]))
        return ConnectedComponentsSummary(
            interpretation="weakly_connected_components",
            component_count=len(comps),
            components=comps,
        )

    def _compute_insights(self) -> DependencyInsights:
        most_depended_on_modules = self._rank_nodes(list(self.module_graph.in_degree()))
        modules_with_most_dependencies = self._rank_nodes(list(self.module_graph.out_degree()))

        most_called_functions = self._rank_nodes(list(self.call_graph.in_degree()))
        functions_calling_most = self._rank_nodes(list(self.call_graph.out_degree()))

        class_method_counts = [
            (cid, len(methods)) for cid, methods in self._methods_by_class.items()
        ]
        classes_with_most_methods = self._rank_nodes(class_method_counts)

        # Inheritance edge direction is Child -> Parent, so in_degree equals derived count.
        classes_with_most_derived = self._rank_nodes(list(self.inheritance_graph.in_degree()))

        return DependencyInsights(
            most_depended_on_modules=most_depended_on_modules,
            modules_with_most_dependencies=modules_with_most_dependencies,
            most_called_functions=most_called_functions,
            functions_calling_most=functions_calling_most,
            classes_with_most_methods=classes_with_most_methods,
            classes_with_most_derived_classes=classes_with_most_derived,
            module_connected_components=self._summarize_components(self.module_graph),
            call_connected_components=self._summarize_components(self.call_graph),
        )


def reconstruct_networkx_views(
    report: RepositoryGraphResponse,
) -> dict[str, nx.DiGraph | nx.MultiDiGraph]:
    """Reconstruct typed NetworkX graphs from a persisted RepositoryGraphResponse."""
    structure_graph = nx.node_link_graph(
        report.views.repository_structure.model_dump(), edges="edges"
    )
    module_graph = nx.node_link_graph(
        report.views.module_dependency.model_dump(), edges="edges"
    )
    call_graph = nx.node_link_graph(
        report.views.function_call.model_dump(), edges="edges"
    )
    inheritance_graph = nx.node_link_graph(
        report.views.class_inheritance.model_dump(), edges="edges"
    )

    unified_graph = nx.MultiDiGraph(view="unified")
    for node in report.nodes:
        unified_graph.add_node(node.id, **node.model_dump())
    for edge in report.edges:
        unified_graph.add_edge(
            edge.source,
            edge.target,
            key=edge.edge_type,
            **edge.model_dump(),
        )

    return {
        "repository_structure": structure_graph,
        "module_dependency": module_graph,
        "function_call": call_graph,
        "class_inheritance": inheritance_graph,
        "unified": unified_graph,
    }


class GraphService:
    """Service orchestrating NetworkX dependency graph generation, storage, and queries."""

    GRAPH_FILENAME = "dependency_graph.json"

    def __init__(
        self,
        settings: Settings,
        ast_service: ASTAnalysisService | None = None,
        state_store: MongoStateStoreService | None = None,
    ) -> None:
        self._settings = settings
        self._ast_service = ast_service or ASTAnalysisService(settings=settings)
        self._state_store = state_store or MongoStateStoreService(settings)

    def _get_workspace_dir(self, repository_id: str) -> Path:
        validated_id = validate_repository_id(repository_id)
        storage_dir = self._settings.get_storage_dir()
        workspace_dir = (storage_dir / validated_id).resolve()
        if not workspace_dir.is_relative_to(storage_dir):
            raise InvalidRepositoryIdError("Invalid repository workspace path.")
        return workspace_dir

    def generate_graph(self, repository_id: str) -> GraphGenerationResponse:
        """Build NetworkX dependency graphs from the repository's persisted AST analysis."""
        ast_report = self._ast_service.get_repository_analysis(repository_id)
        workspace_dir = self._get_workspace_dir(ast_report.repository_id)
        graph_path = workspace_dir / self.GRAPH_FILENAME

        builder = _RepositoryGraphBuilder(ast_report)
        graph_report = builder.build()

        graph_path.write_text(graph_report.model_dump_json(indent=2), encoding="utf-8")
        self._state_store.save_dependency_graph(graph_report)
        logger.info(
            "Generated dependency graph for %s (nodes=%d, edges=%d)",
            ast_report.repository_id,
            graph_report.statistics.total_nodes,
            graph_report.statistics.total_edges,
        )

        return GraphGenerationResponse(
            repository_id=graph_report.repository_id,
            status="completed",
            generated_at=graph_report.generated_at,
            node_count=graph_report.statistics.total_nodes,
            edge_count=graph_report.statistics.total_edges,
            statistics=graph_report.statistics,
        )

    def get_graph(self, repository_id: str) -> RepositoryGraphResponse:
        """Load the persisted dependency graph JSON without regenerating it."""
        validated_id = validate_repository_id(repository_id)
        # Ensure repository exists (raises 404 RepositoryNotFoundError if not)
        self._ast_service._inventory_service.get_repository_inventory(validated_id)
        workspace_dir = self._get_workspace_dir(validated_id)
        graph_path = workspace_dir / self.GRAPH_FILENAME

        if not graph_path.is_file():
            restored = self._state_store.load_dependency_graph(validated_id)
            if restored is not None:
                workspace_dir.mkdir(parents=True, exist_ok=True)
                graph_path.write_text(restored.model_dump_json(indent=2), encoding="utf-8")
                return restored
            raise GraphNotFoundError(
                f"Dependency graph has not been generated for repository '{validated_id}'. Run AST and graph analysis first."
            )

        try:
            raw_json = graph_path.read_text(encoding="utf-8")
            return RepositoryGraphResponse.model_validate_json(raw_json)
        except (OSError, json.JSONDecodeError, ValidationError) as exc:
            logger.error("Corrupted dependency graph for %s: %s", validated_id, exc)
            raise GraphCorruptedError(
                "Stored dependency graph JSON is unreadable or corrupted."
            ) from exc

    def get_statistics(self, repository_id: str) -> GraphStatisticsResponse:
        """Return graph statistics and dependency insights for an analyzed repository."""
        report = self.get_graph(repository_id)
        return GraphStatisticsResponse(
            repository_id=report.repository_id,
            generated_at=report.generated_at,
            statistics=report.statistics,
            insights=report.insights,
        )

    def get_node_relationships(
        self, repository_id: str, node_id: str
    ) -> NodeRelationshipsResponse:
        """Return node metadata, incoming/outgoing edges, and related nodes for node_id."""
        report = self.get_graph(repository_id)
        nodes_by_id = {n.id: n for n in report.nodes}
        target_node = nodes_by_id.get(node_id)
        if target_node is None:
            raise GraphNodeNotFoundError(f"Graph node '{node_id}' was not found.")

        incoming = [e for e in report.edges if e.target == node_id]
        outgoing = [e for e in report.edges if e.source == node_id]

        related_ids: list[str] = []
        for edge in incoming:
            if edge.source != node_id and edge.source not in related_ids:
                related_ids.append(edge.source)
        for edge in outgoing:
            if edge.target != node_id and edge.target not in related_ids:
                related_ids.append(edge.target)

        related_nodes = [nodes_by_id[nid] for nid in related_ids if nid in nodes_by_id]

        return NodeRelationshipsResponse(
            repository_id=report.repository_id,
            node=target_node,
            incoming_edges=incoming,
            outgoing_edges=outgoing,
            related_nodes=related_nodes,
            unresolved_calls=[c for c in report.unresolved_calls if c.source_node_id == node_id],
            ambiguous_calls=[c for c in report.ambiguous_calls if c.source_node_id == node_id],
            unresolved_imports=[
                i for i in report.unresolved_imports if i.source_node_id == node_id
            ],
        )

    def traverse_graph(
        self,
        repository_id: str,
        *,
        start_node: str,
        algorithm: str = "bfs",
        relationship_type: str | None = None,
        max_depth: int | None = None,
    ) -> GraphTraversalResponse:
        """Execute BFS or DFS traversal from start_node over the selected graph view."""
        algo_norm = algorithm.strip().lower()
        if algo_norm not in {"bfs", "dfs"}:
            raise InvalidGraphQueryError("Query parameter 'algorithm' must be 'bfs' or 'dfs'.")

        rel_norm: EdgeType | None = None
        if relationship_type is not None and relationship_type.strip():
            candidate = relationship_type.strip().lower()
            if candidate not in _VALID_EDGE_TYPES:
                raise InvalidGraphQueryError(
                    "Query parameter 'relationship_type' must be one of: imports, calls, contains, inherits."
                )
            rel_norm = candidate  # type: ignore[assignment]

        if max_depth is not None and max_depth < 0:
            raise InvalidGraphQueryError("Query parameter 'max_depth' must be >= 0.")

        report = self.get_graph(repository_id)
        nodes_by_id = {n.id: n for n in report.nodes}
        if start_node not in nodes_by_id:
            raise GraphNodeNotFoundError(f"Start node '{start_node}' was not found in graph.")

        views = reconstruct_networkx_views(report)
        if rel_norm == "imports":
            target_graph = views["module_dependency"]
        elif rel_norm == "calls":
            target_graph = views["function_call"]
        elif rel_norm == "inherits":
            target_graph = views["class_inheritance"]
        elif rel_norm == "contains":
            target_graph = views["repository_structure"]
        else:
            target_graph = views["unified"]

        if start_node not in target_graph:
            return GraphTraversalResponse(
                repository_id=report.repository_id,
                start_node=start_node,
                algorithm=algo_norm,  # type: ignore[arg-type]
                relationship_type=rel_norm,
                max_depth=max_depth,
                visited_count=1,
                visited_nodes=[nodes_by_id[start_node]],
                traversed_edges=[],
                depths={start_node: 0},
            )

        edge_lookup: dict[tuple[str, str], list[GraphEdge]] = {}
        for edge in report.edges:
            if rel_norm is not None and edge.edge_type != rel_norm:
                continue
            edge_lookup.setdefault((edge.source, edge.target), []).append(edge)

        raw_edges = (
            list(nx.bfs_edges(target_graph, source=start_node, depth_limit=max_depth))
            if algo_norm == "bfs"
            else list(nx.dfs_edges(target_graph, source=start_node, depth_limit=max_depth))
        )

        visited_ids: list[str] = [start_node]
        depths: dict[str, int] = {start_node: 0}
        traversed_edges: list[GraphEdge] = []

        for u, v in raw_edges:
            if v not in depths:
                depths[v] = depths.get(u, 0) + 1
                visited_ids.append(v)
            traversed_edges.extend(edge_lookup.get((u, v), []))

        visited_nodes = [nodes_by_id[nid] for nid in visited_ids if nid in nodes_by_id]

        return GraphTraversalResponse(
            repository_id=report.repository_id,
            start_node=start_node,
            algorithm=algo_norm,  # type: ignore[arg-type]
            relationship_type=rel_norm,
            max_depth=max_depth,
            visited_count=len(visited_nodes),
            visited_nodes=visited_nodes,
            traversed_edges=traversed_edges,
            depths=depths,
        )

    def find_shortest_path(
        self, repository_id: str, *, source: str, target: str
    ) -> ShortestPathResponse:
        """Compute shortest directed path between two nodes in the function call graph."""
        if not source.strip() or not target.strip():
            raise InvalidGraphQueryError("Both 'source' and 'target' node IDs are required.")

        report = self.get_graph(repository_id)
        nodes_by_id = {n.id: n for n in report.nodes}
        if source not in nodes_by_id:
            raise GraphNodeNotFoundError(f"Source node '{source}' was not found in graph.")
        if target not in nodes_by_id:
            raise GraphNodeNotFoundError(f"Target node '{target}' was not found in graph.")

        call_graph = reconstruct_networkx_views(report)["function_call"]

        if source not in call_graph or target not in call_graph:
            return ShortestPathResponse(
                repository_id=report.repository_id,
                source=source,
                target=target,
                path_exists=False,
                length=0,
                path=[],
                nodes=[],
            )

        try:
            ordered_path = nx.shortest_path(call_graph, source=source, target=target)
        except (nx.NetworkXNoPath, nx.NodeNotFound):
            return ShortestPathResponse(
                repository_id=report.repository_id,
                source=source,
                target=target,
                path_exists=False,
                length=0,
                path=[],
                nodes=[],
            )

        path_nodes = [nodes_by_id[nid] for nid in ordered_path if nid in nodes_by_id]
        return ShortestPathResponse(
            repository_id=report.repository_id,
            source=source,
            target=target,
            path_exists=True,
            length=max(len(ordered_path) - 1, 0),
            path=ordered_path,
            nodes=path_nodes,
        )

    def detect_cycles(self, repository_id: str) -> CircularDependenciesResponse:
        """Detect circular import dependencies in the directed module dependency graph."""
        report = self.get_graph(repository_id)
        module_graph = reconstruct_networkx_views(report)["module_dependency"]

        is_acyclic = nx.is_directed_acyclic_graph(module_graph)
        detected: list[list[str]] = []
        if not is_acyclic:
            for idx, cycle in enumerate(nx.simple_cycles(module_graph)):
                if idx >= _MAX_CYCLES_REPORTED:
                    break
                # Canonicalize rotation so smallest node ID appears first
                min_pos = min(range(len(cycle)), key=lambda i: cycle[i])
                rotated = cycle[min_pos:] + cycle[:min_pos]
                detected.append(rotated)
            detected.sort(key=lambda c: (len(c), c))

        cycles = [ModuleCycle(length=len(c), modules=c) for c in detected]
        return CircularDependenciesResponse(
            repository_id=report.repository_id,
            is_acyclic=is_acyclic,
            has_cycles=not is_acyclic,
            cycle_count=len(cycles),
            cycles=cycles,
        )
