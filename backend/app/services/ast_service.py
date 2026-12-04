"""Static Python AST code analysis engine and report persistence service."""

import ast
from datetime import datetime, timezone
import io
import json
from pathlib import Path, PurePosixPath
import re
import tokenize
from typing import Iterable, Literal

from pydantic import ValidationError

from app.core.config import Settings
from app.core.exceptions import (
    AnalysisCorruptedError,
    AnalysisFileNotFoundError,
    AnalysisNotFoundError,
    InvalidFilePathError,
    InvalidRepositoryIdError,
)
from app.core.logging import get_logger
from app.schemas.ast_analysis import (
    AnalysisStatistics,
    AnalysisSummary,
    ClassInfo,
    ConstructorInfo,
    FileAnalysisError,
    FunctionCallInfo,
    FunctionInfo,
    FunctionParameters,
    ImportInfo,
    ImportNameInfo,
    MethodInfo,
    ModuleAnalysis,
    ParameterInfo,
    RepositoryAnalysisResponse,
    VariableAssignmentInfo,
)
from app.services.inventory_service import (
    RepositoryInventoryService,
    validate_repository_id,
)
from app.services.state_store_service import MongoStateStoreService

logger = get_logger(__name__)

_DRIVE_LETTER_PATTERN = re.compile(r"^[A-Za-z]:")
_SPECIAL_METHOD_DECORATORS = frozenset({"staticmethod", "classmethod", "property"})


def module_name_from_path(file_path: str) -> str:
    """Derive a dotted Python module name from a repository-relative POSIX file path."""
    posix = PurePosixPath(file_path)
    parts = list(posix.with_suffix("").parts)
    if len(parts) > 1 and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _safe_unparse(node: ast.AST | None) -> str | None:
    """Convert an AST expression node back into source text when available."""
    if node is None:
        return None
    try:
        return ast.unparse(node)
    except Exception:
        return None


def _count_comment_lines(source: str) -> int:
    """Count distinct lines containing Python comments using tokenize with safe fallback."""
    comment_lines: set[int] = set()
    try:
        tokens = tokenize.generate_tokens(io.StringIO(source).readline)
        for tok in tokens:
            if tok.type == tokenize.COMMENT:
                comment_lines.add(tok.start[0])
        return len(comment_lines)
    except (tokenize.TokenError, IndentationError):
        return sum(1 for line in source.splitlines() if line.lstrip().startswith("#"))


def _extract_parameters(args_node: ast.arguments) -> FunctionParameters:
    """Extract categorized parameters, type annotations, and defaults from ast.arguments."""
    positional_combined = list(args_node.posonlyargs) + list(args_node.args)
    defaults = list(args_node.defaults)
    first_default_idx = len(positional_combined) - len(defaults)

    positional_only: list[ParameterInfo] = []
    positional: list[ParameterInfo] = []

    num_posonly = len(args_node.posonlyargs)
    for idx, arg in enumerate(positional_combined):
        default_node = defaults[idx - first_default_idx] if idx >= first_default_idx else None
        is_posonly = idx < num_posonly
        param = ParameterInfo(
            name=arg.arg,
            kind="positional_only" if is_posonly else "positional_or_keyword",
            annotation=_safe_unparse(arg.annotation),
            default=_safe_unparse(default_node),
        )
        if is_posonly:
            positional_only.append(param)
        else:
            positional.append(param)

    var_positional: ParameterInfo | None = None
    if args_node.vararg is not None:
        var_positional = ParameterInfo(
            name=args_node.vararg.arg,
            kind="var_positional",
            annotation=_safe_unparse(args_node.vararg.annotation),
        )

    keyword_only: list[ParameterInfo] = []
    for arg, default_node in zip(args_node.kwonlyargs, args_node.kw_defaults):
        keyword_only.append(
            ParameterInfo(
                name=arg.arg,
                kind="keyword_only",
                annotation=_safe_unparse(arg.annotation),
                default=_safe_unparse(default_node),
            )
        )

    var_keyword: ParameterInfo | None = None
    if args_node.kwarg is not None:
        var_keyword = ParameterInfo(
            name=args_node.kwarg.arg,
            kind="var_keyword",
            annotation=_safe_unparse(args_node.kwarg.annotation),
        )

    return FunctionParameters(
        positional_only=positional_only,
        positional=positional,
        var_positional=var_positional,
        keyword_only=keyword_only,
        var_keyword=var_keyword,
    )


def _extract_attribute_chain(node: ast.expr) -> list[str] | None:
    """Return dotted attribute parts when an expression is a static Name/Attribute chain."""
    parts: list[str] = []
    current: ast.expr = node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if isinstance(current, ast.Name):
        parts.append(current.id)
        parts.reverse()
        return parts
    return None


def _extract_call_info(
    call_node: ast.Call,
    *,
    source_file: str,
    parent_function: str | None,
) -> FunctionCallInfo:
    """Extract structured metadata from an ast.Call node without inventing runtime targets."""
    func = call_node.func
    line_number = getattr(call_node, "lineno", 1)

    if isinstance(func, ast.Name):
        return FunctionCallInfo(
            name=func.id,
            qualified_name=func.id,
            source_file=source_file,
            parent_function=parent_function,
            line_number=line_number,
            call_type="function_call",
        )

    if isinstance(func, ast.Attribute):
        if (
            isinstance(func.value, ast.Call)
            and isinstance(func.value.func, ast.Name)
            and func.value.func.id == "super"
        ):
            return FunctionCallInfo(
                name=func.attr,
                qualified_name=f"super().{func.attr}",
                source_file=source_file,
                parent_function=parent_function,
                line_number=line_number,
                call_type="super_call",
            )

        chain = _extract_attribute_chain(func)
        if chain is not None:
            qualified = ".".join(chain)
            call_type: Literal["self_method_call", "attribute_call"] = (
                "self_method_call" if chain[0] in {"self", "cls"} else "attribute_call"
            )
            return FunctionCallInfo(
                name=func.attr,
                qualified_name=qualified,
                source_file=source_file,
                parent_function=parent_function,
                line_number=line_number,
                call_type=call_type,
            )

        return FunctionCallInfo(
            name=func.attr,
            qualified_name=None,
            source_file=source_file,
            parent_function=parent_function,
            line_number=line_number,
            call_type="attribute_call",
        )

    expr_repr = _safe_unparse(func) or "<dynamic>"
    return FunctionCallInfo(
        name=expr_repr[:100],
        qualified_name=None,
        source_file=source_file,
        parent_function=parent_function,
        line_number=line_number,
        call_type="dynamic_call",
    )


def _infer_value_type(value_node: ast.expr | None) -> str | None:
    """Best-effort static value type classification without runtime type inference."""
    if value_node is None:
        return None
    if isinstance(value_node, ast.Constant):
        if value_node.value is None:
            return "NoneType"
        if isinstance(value_node.value, bool):
            return "bool"
        return type(value_node.value).__name__
    if isinstance(value_node, (ast.List, ast.ListComp)):
        return "list"
    if isinstance(value_node, (ast.Dict, ast.DictComp)):
        return "dict"
    if isinstance(value_node, (ast.Set, ast.SetComp)):
        return "set"
    if isinstance(value_node, ast.Tuple):
        return "tuple"
    if isinstance(value_node, ast.JoinedStr):
        return "str"
    if isinstance(value_node, ast.Lambda):
        return "callable"
    if isinstance(value_node, ast.Call):
        if isinstance(value_node.func, ast.Name):
            return f"call:{value_node.func.id}"
        chain = _extract_attribute_chain(value_node.func)
        if chain is not None:
            return f"call:{'.'.join(chain)}"
        return "call"
    return None


def _extract_target_names(target: ast.expr) -> list[str]:
    """Extract assigned variable or attribute target names from an assignment target."""
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, ast.Attribute):
        rendered = _safe_unparse(target)
        return [rendered] if rendered else [target.attr]
    if isinstance(target, (ast.Tuple, ast.List)):
        names: list[str] = []
        for elt in target.elts:
            names.extend(_extract_target_names(elt))
        return names
    if isinstance(target, ast.Starred):
        return _extract_target_names(target.value)
    if isinstance(target, ast.Subscript):
        rendered = _safe_unparse(target)
        return [rendered] if rendered else []
    return []


def _decorator_base_name(decorator: ast.expr) -> str | None:
    """Return the terminal identifier name of a simple decorator expression."""
    if isinstance(decorator, ast.Name):
        return decorator.id
    if isinstance(decorator, ast.Attribute):
        return decorator.attr
    return None


def _classify_method_type(
    decorators: list[ast.expr], *, is_async: bool
) -> Literal[
    "instance",
    "staticmethod",
    "classmethod",
    "property",
    "async_instance",
    "async_staticmethod",
    "async_classmethod",
    "async_property",
]:
    """Identify standard method kind while leaving non-standard decorators as instance methods."""
    base_names = {_decorator_base_name(dec) for dec in decorators} & _SPECIAL_METHOD_DECORATORS
    if "staticmethod" in base_names:
        return "async_staticmethod" if is_async else "staticmethod"
    if "classmethod" in base_names:
        return "async_classmethod" if is_async else "classmethod"
    if "property" in base_names:
        return "async_property" if is_async else "property"
    return "async_instance" if is_async else "instance"


def _iter_calls_in_expr(node: ast.AST) -> Iterable[ast.Call]:
    """Yield ast.Call nodes in source order within an expression subtree."""
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            yield child


class _ModuleASTAnalyzer:
    """Scope-aware recursive AST analyzer for a single Python module."""

    def __init__(self, *, file_path: str, module_name: str) -> None:
        self.file_path = file_path
        self.module_name = module_name
        self.functions: list[FunctionInfo] = []
        self.classes: list[ClassInfo] = []
        self.imports: list[ImportInfo] = []
        self.function_calls: list[FunctionCallInfo] = []
        self.module_assignments: list[VariableAssignmentInfo] = []

    def analyze(self, tree: ast.Module, source: str) -> ModuleAnalysis:
        """Analyze a parsed ast.Module and return structured ModuleAnalysis."""
        lines = source.splitlines()
        total_lines = len(lines)
        non_empty_lines = sum(1 for line in lines if line.strip())
        comment_lines = _count_comment_lines(source)
        docstring = ast.get_docstring(tree, clean=True)

        self._walk_statements(
            tree.body,
            scope="module",
            scope_qname=self.module_name,
            parent_class_qname=None,
            parent_function_qname=None,
            calls_sink=self.function_calls,
            assignments_sink=self.module_assignments,
            methods_sink=None,
            nested_functions_sink=None,
            nested_classes_sink=None,
        )

        total_methods = sum(len(cls.methods) for cls in self.classes)
        self.functions.sort(key=lambda fn: (fn.start_line, fn.end_line))
        self.classes.sort(key=lambda cls: (cls.start_line, cls.end_line))
        return ModuleAnalysis(
            file_path=self.file_path,
            module_name=self.module_name,
            status="completed",
            docstring=docstring,
            total_lines=total_lines,
            non_empty_lines=non_empty_lines,
            comment_lines=comment_lines,
            total_functions=len(self.functions),
            total_classes=len(self.classes),
            total_methods=total_methods,
            total_imports=len(self.imports),
            total_function_calls=len(self.function_calls),
            functions=self.functions,
            classes=self.classes,
            imports=self.imports,
            function_calls=self.function_calls,
            assignments=self.module_assignments,
            error=None,
        )

    def _record_calls_from_expr(
        self,
        expr: ast.AST | None,
        *,
        parent_function: str | None,
        calls_sink: list[FunctionCallInfo],
    ) -> None:
        if expr is None:
            return
        extracted = [
            _extract_call_info(
                call_node,
                source_file=self.file_path,
                parent_function=parent_function,
            )
            for call_node in _iter_calls_in_expr(expr)
        ]
        extracted.sort(key=lambda item: item.line_number)
        for call_info in extracted:
            calls_sink.append(call_info)
            if calls_sink is not self.function_calls:
                self.function_calls.append(call_info)

    def _record_import(self, node: ast.Import | ast.ImportFrom) -> None:
        if isinstance(node, ast.Import):
            self.imports.append(
                ImportInfo(
                    type="import",
                    module=None,
                    names=[
                        ImportNameInfo(name=alias.name, alias=alias.asname)
                        for alias in node.names
                    ],
                    level=0,
                    source_file=self.file_path,
                    line_number=node.lineno,
                )
            )
        else:
            self.imports.append(
                ImportInfo(
                    type="from_import",
                    module=node.module,
                    names=[
                        ImportNameInfo(name=alias.name, alias=alias.asname)
                        for alias in node.names
                    ],
                    level=node.level,
                    source_file=self.file_path,
                    line_number=node.lineno,
                )
            )

    def _record_assignment(
        self,
        stmt: ast.Assign | ast.AnnAssign | ast.AugAssign,
        *,
        scope: Literal["module", "class", "function", "method"],
        scope_qname: str,
        parent_function: str | None,
        calls_sink: list[FunctionCallInfo],
        assignments_sink: list[VariableAssignmentInfo],
    ) -> None:
        parent_name = None if scope == "module" else scope_qname

        if isinstance(stmt, ast.Assign):
            value_type = _infer_value_type(stmt.value)
            for target in stmt.targets:
                self._record_calls_from_expr(
                    target, parent_function=parent_function, calls_sink=calls_sink
                )
                for name in _extract_target_names(target):
                    assignments_sink.append(
                        VariableAssignmentInfo(
                            name=name,
                            scope=scope,
                            parent_name=parent_name,
                            line_number=stmt.lineno,
                            value_type=value_type,
                            annotation=None,
                        )
                    )
            self._record_calls_from_expr(
                stmt.value, parent_function=parent_function, calls_sink=calls_sink
            )
        elif isinstance(stmt, ast.AnnAssign):
            annotation = _safe_unparse(stmt.annotation)
            value_type = _infer_value_type(stmt.value) or annotation
            self._record_calls_from_expr(
                stmt.target, parent_function=parent_function, calls_sink=calls_sink
            )
            self._record_calls_from_expr(
                stmt.value, parent_function=parent_function, calls_sink=calls_sink
            )
            for name in _extract_target_names(stmt.target):
                assignments_sink.append(
                    VariableAssignmentInfo(
                        name=name,
                        scope=scope,
                        parent_name=parent_name,
                        line_number=stmt.lineno,
                        value_type=value_type,
                        annotation=annotation,
                    )
                )
        else:
            value_type = _infer_value_type(stmt.value)
            self._record_calls_from_expr(
                stmt.target, parent_function=parent_function, calls_sink=calls_sink
            )
            self._record_calls_from_expr(
                stmt.value, parent_function=parent_function, calls_sink=calls_sink
            )
            for name in _extract_target_names(stmt.target):
                assignments_sink.append(
                    VariableAssignmentInfo(
                        name=name,
                        scope=scope,
                        parent_name=parent_name,
                        line_number=stmt.lineno,
                        value_type=value_type,
                        annotation=None,
                    )
                )

    def _extract_non_body_expressions(self, stmt: ast.stmt) -> list[ast.AST]:
        """Collect direct expression fields of a compound statement without entering child statements."""
        exprs: list[ast.AST] = []
        for field_name, value in ast.iter_fields(stmt):
            if field_name in {"body", "orelse", "finalbody", "handlers", "cases"}:
                continue
            if isinstance(value, ast.AST):
                exprs.append(value)
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, ast.AST):
                        exprs.append(item)
        return exprs

    def _iter_child_statement_lists(self, stmt: ast.stmt) -> Iterable[list[ast.stmt]]:
        """Yield nested statement suites inside compound control-flow statements."""
        for attr in ("body", "orelse", "finalbody"):
            suite = getattr(stmt, attr, None)
            if isinstance(suite, list):
                yield suite
        handlers = getattr(stmt, "handlers", None)
        if isinstance(handlers, list):
            for handler in handlers:
                if hasattr(handler, "body") and isinstance(handler.body, list):
                    yield handler.body
        cases = getattr(stmt, "cases", None)
        if isinstance(cases, list):
            for case in cases:
                if hasattr(case, "body") and isinstance(case.body, list):
                    yield case.body

    def _walk_statements(
        self,
        stmts: list[ast.stmt],
        *,
        scope: Literal["module", "class", "function", "method"],
        scope_qname: str,
        parent_class_qname: str | None,
        parent_function_qname: str | None,
        calls_sink: list[FunctionCallInfo],
        assignments_sink: list[VariableAssignmentInfo],
        methods_sink: list[MethodInfo] | None,
        nested_functions_sink: list[str] | None,
        nested_classes_sink: list[str] | None,
    ) -> None:
        for stmt in stmts:
            if isinstance(stmt, (ast.Import, ast.ImportFrom)):
                self._record_import(stmt)
                continue

            if isinstance(stmt, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                self._record_assignment(
                    stmt,
                    scope=scope,
                    scope_qname=scope_qname,
                    parent_function=parent_function_qname,
                    calls_sink=calls_sink,
                    assignments_sink=assignments_sink,
                )
                continue

            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for dec in stmt.decorator_list:
                    self._record_calls_from_expr(
                        dec, parent_function=parent_function_qname, calls_sink=calls_sink
                    )
                for default_expr in list(stmt.args.defaults) + [
                    d for d in stmt.args.kw_defaults if d is not None
                ]:
                    self._record_calls_from_expr(
                        default_expr,
                        parent_function=parent_function_qname,
                        calls_sink=calls_sink,
                    )

                if scope == "class" and methods_sink is not None and parent_class_qname is not None:
                    method_info = self._analyze_method(
                        stmt, parent_class_qname=parent_class_qname
                    )
                    methods_sink.append(method_info)
                else:
                    fn_info = self._analyze_function(
                        stmt,
                        scope_prefix=scope_qname,
                        parent_function_qname=parent_function_qname,
                        is_nested=(scope in {"function", "method"}),
                    )
                    self.functions.append(fn_info)
                    if nested_functions_sink is not None:
                        nested_functions_sink.append(fn_info.qualified_name)
                continue

            if isinstance(stmt, ast.ClassDef):
                for dec in stmt.decorator_list:
                    self._record_calls_from_expr(
                        dec, parent_function=parent_function_qname, calls_sink=calls_sink
                    )
                for base in stmt.bases:
                    self._record_calls_from_expr(
                        base, parent_function=parent_function_qname, calls_sink=calls_sink
                    )
                for kw in stmt.keywords:
                    self._record_calls_from_expr(
                        kw.value, parent_function=parent_function_qname, calls_sink=calls_sink
                    )

                cls_info = self._analyze_class(
                    stmt,
                    scope_prefix=scope_qname,
                    parent_class_qname=parent_class_qname if scope == "class" else None,
                    is_nested=(scope in {"class", "function", "method"}),
                )
                if nested_classes_sink is not None:
                    nested_classes_sink.append(cls_info.qualified_name)
                continue

            # Expressions or compound control-flow statements within the current scope
            for expr in self._extract_non_body_expressions(stmt):
                self._record_calls_from_expr(
                    expr, parent_function=parent_function_qname, calls_sink=calls_sink
                )

            if isinstance(stmt, ast.Try):
                for handler in stmt.handlers:
                    if handler.type is not None:
                        self._record_calls_from_expr(
                            handler.type,
                            parent_function=parent_function_qname,
                            calls_sink=calls_sink,
                        )
            elif isinstance(stmt, ast.Match):
                for case in stmt.cases:
                    if case.guard is not None:
                        self._record_calls_from_expr(
                            case.guard,
                            parent_function=parent_function_qname,
                            calls_sink=calls_sink,
                        )

            for child_suite in self._iter_child_statement_lists(stmt):
                self._walk_statements(
                    child_suite,
                    scope=scope,
                    scope_qname=scope_qname,
                    parent_class_qname=parent_class_qname,
                    parent_function_qname=parent_function_qname,
                    calls_sink=calls_sink,
                    assignments_sink=assignments_sink,
                    methods_sink=methods_sink,
                    nested_functions_sink=nested_functions_sink,
                    nested_classes_sink=nested_classes_sink,
                )

    def _analyze_function(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        *,
        scope_prefix: str,
        parent_function_qname: str | None,
        is_nested: bool,
    ) -> FunctionInfo:
        qname = f"{scope_prefix}.{node.name}"
        is_async = isinstance(node, ast.AsyncFunctionDef)
        start_line = node.lineno
        end_line = node.end_lineno or node.lineno

        fn_calls: list[FunctionCallInfo] = []
        fn_assignments: list[VariableAssignmentInfo] = []
        nested_fns: list[str] = []

        self._walk_statements(
            node.body,
            scope="function",
            scope_qname=qname,
            parent_class_qname=None,
            parent_function_qname=qname,
            calls_sink=fn_calls,
            assignments_sink=fn_assignments,
            methods_sink=None,
            nested_functions_sink=nested_fns,
            nested_classes_sink=None,
        )

        return FunctionInfo(
            name=node.name,
            qualified_name=qname,
            parent_module=self.module_name,
            parent_class=None,
            parent_function=parent_function_qname,
            is_nested=is_nested,
            function_type="async" if is_async else "regular",
            parameters=_extract_parameters(node.args),
            return_annotation=_safe_unparse(node.returns),
            docstring=ast.get_docstring(node, clean=True),
            decorators=[d for d in (_safe_unparse(dec) for dec in node.decorator_list) if d],
            start_line=start_line,
            end_line=end_line,
            line_count=max(end_line - start_line + 1, 1),
            calls=fn_calls,
            assignments=fn_assignments,
            nested_functions=nested_fns,
        )

    def _analyze_method(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        *,
        parent_class_qname: str,
    ) -> MethodInfo:
        qname = f"{parent_class_qname}.{node.name}"
        is_async = isinstance(node, ast.AsyncFunctionDef)
        start_line = node.lineno
        end_line = node.end_lineno or node.lineno

        method_calls: list[FunctionCallInfo] = []
        method_assignments: list[VariableAssignmentInfo] = []

        self._walk_statements(
            node.body,
            scope="method",
            scope_qname=qname,
            parent_class_qname=parent_class_qname,
            parent_function_qname=qname,
            calls_sink=method_calls,
            assignments_sink=method_assignments,
            methods_sink=None,
            nested_functions_sink=None,
            nested_classes_sink=None,
        )

        return MethodInfo(
            name=node.name,
            qualified_name=qname,
            parent_module=self.module_name,
            parent_class=parent_class_qname,
            method_type=_classify_method_type(node.decorator_list, is_async=is_async),
            is_async=is_async,
            parameters=_extract_parameters(node.args),
            return_annotation=_safe_unparse(node.returns),
            docstring=ast.get_docstring(node, clean=True),
            decorators=[d for d in (_safe_unparse(dec) for dec in node.decorator_list) if d],
            start_line=start_line,
            end_line=end_line,
            line_count=max(end_line - start_line + 1, 1),
            calls=method_calls,
            assignments=method_assignments,
        )

    def _analyze_class(
        self,
        node: ast.ClassDef,
        *,
        scope_prefix: str,
        parent_class_qname: str | None,
        is_nested: bool,
    ) -> ClassInfo:
        qname = f"{scope_prefix}.{node.name}"
        start_line = node.lineno
        end_line = node.end_lineno or node.lineno

        methods: list[MethodInfo] = []
        class_assignments: list[VariableAssignmentInfo] = []
        nested_classes: list[str] = []

        self._walk_statements(
            node.body,
            scope="class",
            scope_qname=qname,
            parent_class_qname=qname,
            parent_function_qname=None,
            calls_sink=self.function_calls,
            assignments_sink=class_assignments,
            methods_sink=methods,
            nested_functions_sink=None,
            nested_classes_sink=nested_classes,
        )

        constructor: ConstructorInfo | None = None
        for method in methods:
            if method.name == "__init__":
                seen_attrs: list[str] = []
                for assign in method.assignments:
                    if assign.name.startswith("self.") and assign.name not in seen_attrs:
                        seen_attrs.append(assign.name)
                constructor = ConstructorInfo(
                    exists=True,
                    parameters=method.parameters,
                    docstring=method.docstring,
                    start_line=method.start_line,
                    end_line=method.end_line,
                    assigned_attributes=seen_attrs,
                )
                break

        cls_info = ClassInfo(
            name=node.name,
            qualified_name=qname,
            parent_module=self.module_name,
            parent_class=parent_class_qname,
            is_nested=is_nested,
            base_classes=[b for b in (_safe_unparse(base) for base in node.bases) if b],
            decorators=[d for d in (_safe_unparse(dec) for dec in node.decorator_list) if d],
            docstring=ast.get_docstring(node, clean=True),
            start_line=start_line,
            end_line=end_line,
            line_count=max(end_line - start_line + 1, 1),
            methods=methods,
            constructor=constructor,
            assignments=class_assignments,
            nested_classes=nested_classes,
        )
        self.classes.append(cls_info)
        return cls_info


def analyze_python_source(source: str, *, file_path: str) -> ModuleAnalysis:
    """Parse and analyze a Python source string into a ModuleAnalysis model."""
    module_name = module_name_from_path(file_path)
    try:
        tree = ast.parse(source, filename=file_path)
    except SyntaxError as exc:
        err = FileAnalysisError(
            file_path=file_path,
            error_category="syntax_error",
            message=exc.msg or "Invalid Python syntax.",
            line_number=exc.lineno,
        )
        lines = source.splitlines()
        return ModuleAnalysis(
            file_path=file_path,
            module_name=module_name,
            status="failed",
            total_lines=len(lines),
            non_empty_lines=sum(1 for line in lines if line.strip()),
            error=err,
        )
    except Exception as exc:
        err = FileAnalysisError(
            file_path=file_path,
            error_category="ast_error",
            message=f"AST parsing failed: {type(exc).__name__}",
            line_number=None,
        )
        return ModuleAnalysis(
            file_path=file_path,
            module_name=module_name,
            status="failed",
            error=err,
        )

    analyzer = _ModuleASTAnalyzer(file_path=file_path, module_name=module_name)
    return analyzer.analyze(tree, source)


def analyze_python_file(full_path: Path, *, relative_path: str) -> ModuleAnalysis:
    """Read a Python file safely (respecting PEP 263 encoding cookies) and run AST analysis."""
    module_name = module_name_from_path(relative_path)
    try:
        raw_bytes = full_path.read_bytes()
    except FileNotFoundError:
        return ModuleAnalysis(
            file_path=relative_path,
            module_name=module_name,
            status="failed",
            error=FileAnalysisError(
                file_path=relative_path,
                error_category="file_not_found",
                message="Source file is missing from the repository workspace.",
            ),
        )
    except OSError:
        return ModuleAnalysis(
            file_path=relative_path,
            module_name=module_name,
            status="failed",
            error=FileAnalysisError(
                file_path=relative_path,
                error_category="unreadable_file",
                message="Source file could not be read.",
            ),
        )

    if b"\x00" in raw_bytes[:1024]:
        return ModuleAnalysis(
            file_path=relative_path,
            module_name=module_name,
            status="skipped",
            error=FileAnalysisError(
                file_path=relative_path,
                error_category="binary_file",
                message="File appears to contain binary data and was skipped.",
            ),
        )

    try:
        encoding, _ = tokenize.detect_encoding(io.BytesIO(raw_bytes).readline)
        source = raw_bytes.decode(encoding)
    except (UnicodeDecodeError, SyntaxError, LookupError):
        return ModuleAnalysis(
            file_path=relative_path,
            module_name=module_name,
            status="failed",
            error=FileAnalysisError(
                file_path=relative_path,
                error_category="encoding_error",
                message="Source file encoding could not be decoded.",
            ),
        )

    return analyze_python_source(source, file_path=relative_path)


def validate_relative_file_path(raw_path: str, source_dir: Path) -> str:
    """Validate and normalize a repository-relative file path against traversal."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise InvalidFilePathError("Query parameter 'path' must be a non-empty file path.")

    cleaned = raw_path.strip()
    if "\x00" in cleaned:
        raise InvalidFilePathError("File path contains invalid null bytes.")

    normalized = cleaned.replace("\\", "/")
    if normalized.startswith("/") or _DRIVE_LETTER_PATTERN.match(normalized):
        raise InvalidFilePathError("Absolute or drive-qualified file paths are not allowed.")

    parts = [part for part in normalized.split("/") if part and part != "."]
    if not parts or any(part == ".." for part in parts):
        raise InvalidFilePathError("File path contains invalid traversal segments.")

    source_root = source_dir.resolve()
    resolved_target = (source_root / Path(*parts)).resolve()
    if not resolved_target.is_relative_to(source_root):
        raise InvalidFilePathError("File path escapes the repository workspace.")

    return PurePosixPath(*parts).as_posix()


def _aggregate_statistics(modules: list[ModuleAnalysis]) -> AnalysisStatistics:
    """Compute repository-level AST statistics dynamically from analyzed modules."""
    total_functions = 0
    total_nested_functions = 0
    total_classes = 0
    total_nested_classes = 0
    total_methods = 0
    total_async_functions = 0
    total_imports = 0
    total_function_calls = 0
    total_decorated = 0
    total_inheritance = 0
    total_base_refs = 0

    for mod in modules:
        if mod.status != "completed":
            continue

        total_functions += len(mod.functions)
        total_nested_functions += sum(1 for fn in mod.functions if fn.is_nested)
        total_classes += len(mod.classes)
        total_nested_classes += sum(1 for cls in mod.classes if cls.is_nested)
        total_imports += len(mod.imports)
        total_function_calls += len(mod.function_calls)

        for fn in mod.functions:
            if fn.function_type == "async":
                total_async_functions += 1
            if fn.decorators:
                total_decorated += 1

        for cls in mod.classes:
            if cls.base_classes:
                total_inheritance += 1
                total_base_refs += len(cls.base_classes)
            total_methods += len(cls.methods)
            for method in cls.methods:
                if method.is_async:
                    total_async_functions += 1
                if method.decorators:
                    total_decorated += 1

    return AnalysisStatistics(
        total_functions=total_functions,
        total_nested_functions=total_nested_functions,
        total_classes=total_classes,
        total_nested_classes=total_nested_classes,
        total_methods=total_methods,
        total_async_functions=total_async_functions,
        total_imports=total_imports,
        total_function_calls=total_function_calls,
        total_decorated_functions_and_methods=total_decorated,
        total_inheritance_declarations=total_inheritance,
        total_base_class_references=total_base_refs,
        includes_nested_definitions=True,
    )


class ASTAnalysisService:
    """Orchestrates AST analysis over an ingested repository and persists JSON reports."""

    ANALYSIS_FILENAME = "ast_analysis.json"
    SOURCE_DIRNAME = "source"

    def __init__(
        self,
        settings: Settings,
        inventory_service: RepositoryInventoryService | None = None,
        state_store: MongoStateStoreService | None = None,
    ) -> None:
        self._settings = settings
        self._inventory_service = inventory_service or RepositoryInventoryService(settings=settings)
        self._state_store = state_store or MongoStateStoreService(settings)

    def _get_workspace_dir(self, repository_id: str) -> Path:
        validated_id = validate_repository_id(repository_id)
        storage_dir = self._settings.get_storage_dir()
        workspace_dir = (storage_dir / validated_id).resolve()
        if not workspace_dir.is_relative_to(storage_dir):
            raise InvalidRepositoryIdError("Invalid repository workspace path.")
        return workspace_dir

    def analyze_repository(self, repository_id: str) -> RepositoryAnalysisResponse:
        """Run AST analysis across all Python files listed in the repository's inventory."""
        inventory = self._inventory_service.get_repository_inventory(repository_id)
        workspace_dir = self._get_workspace_dir(inventory.repository.id)
        source_dir = (workspace_dir / self.SOURCE_DIRNAME).resolve()
        analysis_path = workspace_dir / self.ANALYSIS_FILENAME

        modules: list[ModuleAnalysis] = []
        errors: list[FileAnalysisError] = []

        for py_file in inventory.python_files:
            rel_posix = validate_relative_file_path(py_file.path, source_dir)
            full_path = (source_dir / Path(*PurePosixPath(rel_posix).parts)).resolve()
            if not full_path.is_relative_to(source_dir) or full_path.is_symlink():
                mod_result = ModuleAnalysis(
                    file_path=rel_posix,
                    module_name=module_name_from_path(rel_posix),
                    status="skipped",
                    error=FileAnalysisError(
                        file_path=rel_posix,
                        error_category="security_skip",
                        message="File path was skipped due to workspace safety rules.",
                    ),
                )
            else:
                mod_result = analyze_python_file(full_path, relative_path=rel_posix)

            modules.append(mod_result)
            if mod_result.error is not None:
                errors.append(mod_result.error)

        analyzed_files = sum(1 for m in modules if m.status == "completed")
        failed_files = sum(1 for m in modules if m.status == "failed")
        skipped_files = sum(1 for m in modules if m.status == "skipped")

        overall_status: Literal["completed", "completed_with_errors"] = (
            "completed_with_errors" if failed_files > 0 else "completed"
        )

        report = RepositoryAnalysisResponse(
            repository_id=inventory.repository.id,
            analysis=AnalysisSummary(
                status=overall_status,
                analyzed_at=datetime.now(timezone.utc),
                total_files=len(modules),
                analyzed_files=analyzed_files,
                failed_files=failed_files,
                skipped_files=skipped_files,
            ),
            statistics=_aggregate_statistics(modules),
            modules=modules,
            errors=errors,
        )

        analysis_path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
        self._state_store.save_ast_report(report)
        logger.info(
            "Completed AST analysis for %s (analyzed=%d, failed=%d, skipped=%d)",
            inventory.repository.id,
            analyzed_files,
            failed_files,
            skipped_files,
        )
        return report

    def get_repository_analysis(self, repository_id: str) -> RepositoryAnalysisResponse:
        """Load the persisted AST analysis report for a repository without re-running it."""
        # Ensures repository exists and ID is valid (raises 400 or 404).
        inventory = self._inventory_service.get_repository_inventory(repository_id)
        workspace_dir = self._get_workspace_dir(inventory.repository.id)
        analysis_path = workspace_dir / self.ANALYSIS_FILENAME

        if not analysis_path.is_file():
            restored = self._state_store.load_ast_report(inventory.repository.id)
            if restored is not None:
                workspace_dir.mkdir(parents=True, exist_ok=True)
                analysis_path.write_text(restored.model_dump_json(indent=2), encoding="utf-8")
                return restored
            raise AnalysisNotFoundError(
                f"AST analysis has not been performed for repository '{inventory.repository.id}'."
            )

        try:
            raw_json = analysis_path.read_text(encoding="utf-8")
            return RepositoryAnalysisResponse.model_validate_json(raw_json)
        except (OSError, json.JSONDecodeError, ValidationError) as exc:
            logger.error("Corrupted AST analysis for %s: %s", inventory.repository.id, exc)
            raise AnalysisCorruptedError(
                "Stored AST analysis report is unreadable or corrupted."
            ) from exc

    def get_file_analysis(self, repository_id: str, file_path: str) -> ModuleAnalysis:
        """Return the structural AST analysis for a single file within an analyzed repository."""
        report = self.get_repository_analysis(repository_id)
        workspace_dir = self._get_workspace_dir(report.repository_id)
        source_dir = workspace_dir / self.SOURCE_DIRNAME

        normalized_path = validate_relative_file_path(file_path, source_dir)

        for module in report.modules:
            if module.file_path == normalized_path:
                return module

        raise AnalysisFileNotFoundError(
            f"No AST analysis record found for file '{normalized_path}'."
        )
