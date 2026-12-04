"""AST-guided Python source code chunking service for semantic indexing."""

import hashlib
import io
from pathlib import Path, PurePosixPath
import tokenize

from app.core.config import Settings
from app.core.exceptions import NoPythonFilesError
from app.core.logging import get_logger
from app.schemas.ast_analysis import (
    ClassInfo,
    FunctionInfo,
    ImportInfo,
    MethodInfo,
    ModuleAnalysis,
    RepositoryAnalysisResponse,
)
from app.schemas.semantic import ChunkType, CodeChunk
from app.services.ast_service import validate_relative_file_path

logger = get_logger(__name__)


def compute_chunk_content_hash(
    *,
    chunk_type: str,
    qualified_name: str,
    code: str,
    docstring: str | None,
    imports: list[str],
) -> str:
    """Compute a deterministic SHA-256 hash used to detect unchanged chunks."""
    canonical = "\n".join(
        [
            chunk_type,
            qualified_name,
            code,
            docstring or "",
            "|".join(imports),
        ]
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_chunk_id(
    *,
    repository_id: str,
    file_path: str,
    chunk_type: str,
    qualified_name: str,
    start_line: int,
    end_line: int,
) -> str:
    """Create a deterministic, collision-free chunk identifier."""
    return f"{repository_id}::{file_path}::{chunk_type}::{qualified_name}::{start_line}-{end_line}"


def format_import_statement(imp: ImportInfo) -> str:
    """Render an ImportInfo AST object into a compact Python import string."""
    names_rendered = ", ".join(
        f"{item.name} as {item.alias}" if item.alias else item.name for item in imp.names
    )
    if imp.type == "import":
        return f"import {names_rendered}"
    dots = "." * imp.level
    mod_part = imp.module or ""
    return f"from {dots}{mod_part} import {names_rendered}"


def _read_python_source_lines(full_path: Path) -> list[str] | None:
    """Read a Python source file respecting PEP 263 encoding cookies."""
    try:
        raw_bytes = full_path.read_bytes()
    except OSError as exc:
        logger.warning("Skipping unreadable source file %s: %s", full_path.name, exc)
        return None

    if not raw_bytes or b"\x00" in raw_bytes[:1024]:
        return None

    try:
        encoding, _ = tokenize.detect_encoding(io.BytesIO(raw_bytes).readline)
        source = raw_bytes.decode(encoding)
    except (UnicodeDecodeError, SyntaxError, LookupError) as exc:
        logger.warning("Skipping undecodable source file %s: %s", full_path.name, exc)
        return None

    if not source.strip():
        return None
    return source.splitlines()


def _split_line_span_controlled(
    lines: list[str],
    start_line: int,
    end_line: int,
    *,
    max_chars: int,
    overlap_lines: int,
) -> list[tuple[int, int, str]]:
    """Split a large 1-based inclusive line span into character-bounded line windows.

    Never truncates code: every line in [start_line, end_line] is included in at
    least one window.
    """
    if start_line > end_line or start_line < 1:
        return []

    max_end = min(end_line, len(lines))
    windows: list[tuple[int, int, str]] = []
    cursor = start_line

    while cursor <= max_end:
        current_end = cursor
        char_count = len(lines[cursor - 1])

        while current_end + 1 <= max_end:
            next_len = len(lines[current_end]) + 1  # +1 for newline
            if char_count + next_len > max_chars:
                break
            char_count += next_len
            current_end += 1

        chunk_text = "\n".join(lines[cursor - 1 : current_end])
        windows.append((cursor, current_end, chunk_text))

        if current_end >= max_end:
            break

        next_cursor = current_end + 1 - min(overlap_lines, max(current_end - cursor, 0))
        if next_cursor <= cursor:
            next_cursor = current_end + 1
        cursor = next_cursor

    return windows


class CodeChunkingService:
    """Generates AST-aligned, duplicate-free Python code chunks from Phase 2 analysis."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def chunk_repository(
        self,
        *,
        repository_id: str,
        repository_name: str,
        source_dir: Path,
        ast_report: RepositoryAnalysisResponse,
    ) -> list[CodeChunk]:
        """Generate chunks across all completed Python modules in an ingested repository."""
        chunks: list[CodeChunk] = []
        seen_ids: set[str] = set()

        for mod in ast_report.modules:
            if mod.status != "completed":
                continue

            rel_posix = validate_relative_file_path(mod.file_path, source_dir)
            full_path = (source_dir / Path(*PurePosixPath(rel_posix).parts)).resolve()
            if not full_path.is_relative_to(source_dir.resolve()) or full_path.is_symlink():
                continue

            lines = _read_python_source_lines(full_path)
            if not lines:
                continue

            mod_chunks = self.chunk_module(
                repository_id=repository_id,
                repository_name=repository_name,
                module=mod,
                lines=lines,
            )
            for chunk in mod_chunks:
                if chunk.chunk_id not in seen_ids:
                    seen_ids.add(chunk.chunk_id)
                    chunks.append(chunk)

        if not chunks:
            raise NoPythonFilesError(
                "No usable Python code chunks could be extracted from the repository."
            )

        return chunks

    def chunk_module(
        self,
        *,
        repository_id: str,
        repository_name: str,
        module: ModuleAnalysis,
        lines: list[str],
    ) -> list[CodeChunk]:
        """Split a single analyzed Python module into AST-aligned chunks."""
        max_chars = self._settings.CHUNK_MAX_CHARS
        overlap_lines = self._settings.CHUNK_OVERLAP_LINES
        formatted_imports = [format_import_statement(imp) for imp in module.imports]

        module_chunks: list[CodeChunk] = []
        covered_ranges: list[tuple[int, int]] = []

        # 1. Top-level functions (regular & async); nested functions stay inside their outer chunk.
        for fn in module.functions:
            if fn.is_nested:
                continue
            covered_ranges.append((fn.start_line, fn.end_line))
            module_chunks.extend(
                self._build_function_chunks(
                    repository_id=repository_id,
                    repository_name=repository_name,
                    file_path=module.file_path,
                    fn=fn,
                    lines=lines,
                    imports=formatted_imports,
                    max_chars=max_chars,
                    overlap_lines=overlap_lines,
                )
            )

        # 2. Top-level classes (complete when <= max_chars, or split into methods when larger).
        for cls in module.classes:
            if cls.is_nested:
                continue
            covered_ranges.append((cls.start_line, cls.end_line))
            module_chunks.extend(
                self._build_class_chunks(
                    repository_id=repository_id,
                    repository_name=repository_name,
                    file_path=module.file_path,
                    cls=cls,
                    lines=lines,
                    imports=formatted_imports,
                    max_chars=max_chars,
                    overlap_lines=overlap_lines,
                )
            )

        # 3. Module-level code outside top-level functions/classes.
        module_chunks.extend(
            self._build_module_level_chunks(
                repository_id=repository_id,
                repository_name=repository_name,
                module=module,
                lines=lines,
                covered_ranges=covered_ranges,
                imports=formatted_imports,
                max_chars=max_chars,
                overlap_lines=overlap_lines,
            )
        )

        module_chunks.sort(key=lambda c: (c.start_line, c.end_line, c.chunk_id))
        return module_chunks

    def _make_chunk(
        self,
        *,
        repository_id: str,
        repository_name: str,
        file_path: str,
        chunk_type: ChunkType,
        symbol_name: str,
        qualified_name: str,
        start_line: int,
        end_line: int,
        code: str,
        docstring: str | None,
        imports: list[str],
        metadata: dict | None = None,
    ) -> CodeChunk:
        chunk_id = build_chunk_id(
            repository_id=repository_id,
            file_path=file_path,
            chunk_type=chunk_type,
            qualified_name=qualified_name,
            start_line=start_line,
            end_line=end_line,
        )
        content_hash = compute_chunk_content_hash(
            chunk_type=chunk_type,
            qualified_name=qualified_name,
            code=code,
            docstring=docstring,
            imports=imports,
        )
        return CodeChunk(
            chunk_id=chunk_id,
            repository_id=repository_id,
            repository_name=repository_name,
            file_path=file_path,
            chunk_type=chunk_type,
            symbol_name=symbol_name,
            qualified_name=qualified_name,
            start_line=start_line,
            end_line=end_line,
            code=code,
            docstring=docstring,
            imports=imports,
            content_hash=content_hash,
            metadata=metadata or {},
        )

    def _build_function_chunks(
        self,
        *,
        repository_id: str,
        repository_name: str,
        file_path: str,
        fn: FunctionInfo,
        lines: list[str],
        imports: list[str],
        max_chars: int,
        overlap_lines: int,
    ) -> list[CodeChunk]:
        chunk_type: ChunkType = "async_function" if fn.function_type == "async" else "function"
        end_line = min(fn.end_line, len(lines))
        code = "\n".join(lines[fn.start_line - 1 : end_line])
        if not code.strip():
            return []

        base_meta = {
            "decorators": fn.decorators,
            "return_annotation": fn.return_annotation,
            "function_type": fn.function_type,
        }

        if len(code) <= max_chars:
            return [
                self._make_chunk(
                    repository_id=repository_id,
                    repository_name=repository_name,
                    file_path=file_path,
                    chunk_type=chunk_type,
                    symbol_name=fn.name,
                    qualified_name=fn.qualified_name,
                    start_line=fn.start_line,
                    end_line=end_line,
                    code=code,
                    docstring=fn.docstring,
                    imports=imports,
                    metadata=base_meta,
                )
            ]

        windows = _split_line_span_controlled(
            lines, fn.start_line, end_line, max_chars=max_chars, overlap_lines=overlap_lines
        )
        total_parts = len(windows)
        return [
            self._make_chunk(
                repository_id=repository_id,
                repository_name=repository_name,
                file_path=file_path,
                chunk_type=chunk_type,
                symbol_name=fn.name,
                qualified_name=fn.qualified_name,
                start_line=w_start,
                end_line=w_end,
                code=w_code,
                docstring=fn.docstring,
                imports=imports,
                metadata={**base_meta, "part_index": idx + 1, "total_parts": total_parts},
            )
            for idx, (w_start, w_end, w_code) in enumerate(windows)
        ]

    def _build_class_chunks(
        self,
        *,
        repository_id: str,
        repository_name: str,
        file_path: str,
        cls: ClassInfo,
        lines: list[str],
        imports: list[str],
        max_chars: int,
        overlap_lines: int,
    ) -> list[CodeChunk]:
        end_line = min(cls.end_line, len(lines))
        full_code = "\n".join(lines[cls.start_line - 1 : end_line])
        if not full_code.strip():
            return []

        cls_meta = {
            "base_classes": cls.base_classes,
            "decorators": cls.decorators,
            "method_count": len(cls.methods),
        }

        if len(full_code) <= max_chars or not cls.methods:
            if len(full_code) <= max_chars:
                return [
                    self._make_chunk(
                        repository_id=repository_id,
                        repository_name=repository_name,
                        file_path=file_path,
                        chunk_type="class",
                        symbol_name=cls.name,
                        qualified_name=cls.qualified_name,
                        start_line=cls.start_line,
                        end_line=end_line,
                        code=full_code,
                        docstring=cls.docstring,
                        imports=imports,
                        metadata=cls_meta,
                    )
                ]
            # Methodless oversized class: split cleanly via controlled line windows.
            windows = _split_line_span_controlled(
                lines, cls.start_line, end_line, max_chars=max_chars, overlap_lines=overlap_lines
            )
            total_parts = len(windows)
            return [
                self._make_chunk(
                    repository_id=repository_id,
                    repository_name=repository_name,
                    file_path=file_path,
                    chunk_type="class",
                    symbol_name=cls.name,
                    qualified_name=cls.qualified_name,
                    start_line=w_start,
                    end_line=w_end,
                    code=w_code,
                    docstring=cls.docstring,
                    imports=imports,
                    metadata={**cls_meta, "part_index": idx + 1, "total_parts": total_parts},
                )
                for idx, (w_start, w_end, w_code) in enumerate(windows)
            ]

        # Large class with methods: emit class header/preamble + individual method chunks.
        chunks: list[CodeChunk] = []
        first_method_start = min(m.start_line for m in cls.methods)
        preamble_end = max(cls.start_line, first_method_start - 1)
        preamble_code = "\n".join(lines[cls.start_line - 1 : preamble_end])
        if preamble_code.strip():
            for idx, (w_start, w_end, w_code) in enumerate(
                _split_line_span_controlled(
                    lines,
                    cls.start_line,
                    preamble_end,
                    max_chars=max_chars,
                    overlap_lines=overlap_lines,
                )
            ):
                chunks.append(
                    self._make_chunk(
                        repository_id=repository_id,
                        repository_name=repository_name,
                        file_path=file_path,
                        chunk_type="class",
                        symbol_name=cls.name,
                        qualified_name=cls.qualified_name,
                        start_line=w_start,
                        end_line=w_end,
                        code=w_code,
                        docstring=cls.docstring,
                        imports=imports,
                        metadata={**cls_meta, "is_class_header": True, "part_index": idx + 1},
                    )
                )

        for method in cls.methods:
            chunks.extend(
                self._build_method_chunks(
                    repository_id=repository_id,
                    repository_name=repository_name,
                    file_path=file_path,
                    cls=cls,
                    method=method,
                    lines=lines,
                    imports=imports,
                    max_chars=max_chars,
                    overlap_lines=overlap_lines,
                )
            )
        return chunks

    def _build_method_chunks(
        self,
        *,
        repository_id: str,
        repository_name: str,
        file_path: str,
        cls: ClassInfo,
        method: MethodInfo,
        lines: list[str],
        imports: list[str],
        max_chars: int,
        overlap_lines: int,
    ) -> list[CodeChunk]:
        end_line = min(method.end_line, len(lines))
        code = "\n".join(lines[method.start_line - 1 : end_line])
        if not code.strip():
            return []

        method_meta = {
            "parent_class": cls.qualified_name,
            "method_type": method.method_type,
            "is_async": method.is_async,
            "decorators": method.decorators,
            "return_annotation": method.return_annotation,
        }

        if len(code) <= max_chars:
            return [
                self._make_chunk(
                    repository_id=repository_id,
                    repository_name=repository_name,
                    file_path=file_path,
                    chunk_type="method",
                    symbol_name=method.name,
                    qualified_name=method.qualified_name,
                    start_line=method.start_line,
                    end_line=end_line,
                    code=code,
                    docstring=method.docstring,
                    imports=imports,
                    metadata=method_meta,
                )
            ]

        windows = _split_line_span_controlled(
            lines, method.start_line, end_line, max_chars=max_chars, overlap_lines=overlap_lines
        )
        total_parts = len(windows)
        return [
            self._make_chunk(
                repository_id=repository_id,
                repository_name=repository_name,
                file_path=file_path,
                chunk_type="method",
                symbol_name=method.name,
                qualified_name=method.qualified_name,
                start_line=w_start,
                end_line=w_end,
                code=w_code,
                docstring=method.docstring,
                imports=imports,
                metadata={**method_meta, "part_index": idx + 1, "total_parts": total_parts},
            )
            for idx, (w_start, w_end, w_code) in enumerate(windows)
        ]

    def _build_module_level_chunks(
        self,
        *,
        repository_id: str,
        repository_name: str,
        module: ModuleAnalysis,
        lines: list[str],
        covered_ranges: list[tuple[int, int]],
        imports: list[str],
        max_chars: int,
        overlap_lines: int,
    ) -> list[CodeChunk]:
        covered = [False] * (len(lines) + 1)
        for start, end in covered_ranges:
            for ln in range(max(1, start), min(len(lines), end) + 1):
                covered[ln] = True

        # Collect contiguous uncovered line spans containing non-empty code.
        spans: list[tuple[int, int]] = []
        current_start: int | None = None
        for ln in range(1, len(lines) + 1):
            if not covered[ln]:
                if current_start is None:
                    current_start = ln
            else:
                if current_start is not None:
                    spans.append((current_start, ln - 1))
                    current_start = None
        if current_start is not None:
            spans.append((current_start, len(lines)))

        # Keep uncovered module spans if they have meaningful module code
        # (assignments, docstring, or no functions/classes at all).
        meaningful_lines: list[tuple[int, str]] = []
        for s_start, s_end in spans:
            for ln in range(s_start, s_end + 1):
                if lines[ln - 1].strip():
                    meaningful_lines.append((ln, lines[ln - 1]))

        if not meaningful_lines:
            return []

        has_non_import_module_code = bool(module.assignments or module.docstring) or (
            not module.functions and not module.classes
        )
        if not has_non_import_module_code:
            # Skip module chunk if it only consists of import lines already attached to defs/classes.
            return []

        first_ln = meaningful_lines[0][0]
        last_ln = meaningful_lines[-1][0]
        module_code = "\n".join(text for _ln, text in meaningful_lines)

        if len(module_code) <= max_chars:
            return [
                self._make_chunk(
                    repository_id=repository_id,
                    repository_name=repository_name,
                    file_path=module.file_path,
                    chunk_type="module",
                    symbol_name=PurePosixPath(module.file_path).name,
                    qualified_name=module.module_name,
                    start_line=first_ln,
                    end_line=last_ln,
                    code=module_code,
                    docstring=module.docstring,
                    imports=imports,
                    metadata={"assignment_count": len(module.assignments)},
                )
            ]

        # Split large module-level code using the preserved uncovered lines.
        raw_mod_lines = [text for _ln, text in meaningful_lines]
        windows = _split_line_span_controlled(
            raw_mod_lines, 1, len(raw_mod_lines), max_chars=max_chars, overlap_lines=overlap_lines
        )
        total_parts = len(windows)
        chunks: list[CodeChunk] = []
        for idx, (w_start, w_end, w_code) in enumerate(windows):
            actual_start = meaningful_lines[w_start - 1][0]
            actual_end = meaningful_lines[w_end - 1][0]
            chunks.append(
                self._make_chunk(
                    repository_id=repository_id,
                    repository_name=repository_name,
                    file_path=module.file_path,
                    chunk_type="module",
                    symbol_name=PurePosixPath(module.file_path).name,
                    qualified_name=module.module_name,
                    start_line=actual_start,
                    end_line=actual_end,
                    code=w_code,
                    docstring=module.docstring,
                    imports=imports,
                    metadata={
                        "assignment_count": len(module.assignments),
                        "part_index": idx + 1,
                        "total_parts": total_parts,
                    },
                )
            )
        return chunks
