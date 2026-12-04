"""Pydantic schemas for Phase 2 Python AST static code analysis."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class ParameterInfo(BaseModel):
    """Represents a single parameter in a function or method signature."""

    name: str
    kind: Literal[
        "positional_only",
        "positional_or_keyword",
        "var_positional",
        "keyword_only",
        "var_keyword",
    ]
    annotation: str | None = None
    default: str | None = None


class FunctionParameters(BaseModel):
    """Categorized parameters extracted from an ast.arguments node."""

    positional_only: list[ParameterInfo] = Field(default_factory=list)
    positional: list[ParameterInfo] = Field(default_factory=list)
    var_positional: ParameterInfo | None = None
    keyword_only: list[ParameterInfo] = Field(default_factory=list)
    var_keyword: ParameterInfo | None = None


class ImportNameInfo(BaseModel):
    """Single imported symbol and optional alias."""

    name: str
    alias: str | None = None


class ImportInfo(BaseModel):
    """Extracted import or from-import statement."""

    type: Literal["import", "from_import"]
    module: str | None = None
    names: list[ImportNameInfo] = Field(default_factory=list)
    level: int = Field(default=0, ge=0)
    source_file: str
    line_number: int = Field(..., ge=1)


class FunctionCallInfo(BaseModel):
    """Extracted static function or method call expression."""

    name: str
    qualified_name: str | None = None
    source_file: str
    parent_function: str | None = None
    line_number: int = Field(..., ge=1)
    call_type: Literal[
        "function_call",
        "attribute_call",
        "self_method_call",
        "super_call",
        "dynamic_call",
    ]


class VariableAssignmentInfo(BaseModel):
    """Extracted variable assignment with scope and basic inferred value type."""

    name: str
    scope: Literal["module", "class", "function", "method"]
    parent_name: str | None = None
    line_number: int = Field(..., ge=1)
    value_type: str | None = None
    annotation: str | None = None


class FunctionInfo(BaseModel):
    """Extracted standalone or nested Python function definition."""

    name: str
    qualified_name: str
    parent_module: str
    parent_class: str | None = None
    parent_function: str | None = None
    is_nested: bool = False
    function_type: Literal["regular", "async"]
    parameters: FunctionParameters
    return_annotation: str | None = None
    docstring: str | None = None
    decorators: list[str] = Field(default_factory=list)
    start_line: int = Field(..., ge=1)
    end_line: int = Field(..., ge=1)
    line_count: int = Field(..., ge=1)
    calls: list[FunctionCallInfo] = Field(default_factory=list)
    assignments: list[VariableAssignmentInfo] = Field(default_factory=list)
    nested_functions: list[str] = Field(default_factory=list)


class MethodInfo(BaseModel):
    """Extracted method belonging to a Python class."""

    name: str
    qualified_name: str
    parent_module: str
    parent_class: str
    method_type: Literal[
        "instance",
        "staticmethod",
        "classmethod",
        "property",
        "async_instance",
        "async_staticmethod",
        "async_classmethod",
        "async_property",
    ]
    is_async: bool = False
    parameters: FunctionParameters
    return_annotation: str | None = None
    docstring: str | None = None
    decorators: list[str] = Field(default_factory=list)
    start_line: int = Field(..., ge=1)
    end_line: int = Field(..., ge=1)
    line_count: int = Field(..., ge=1)
    calls: list[FunctionCallInfo] = Field(default_factory=list)
    assignments: list[VariableAssignmentInfo] = Field(default_factory=list)


class ConstructorInfo(BaseModel):
    """Metadata extracted from a class's __init__ constructor when present."""

    exists: bool = False
    parameters: FunctionParameters | None = None
    docstring: str | None = None
    start_line: int | None = None
    end_line: int | None = None
    assigned_attributes: list[str] = Field(default_factory=list)


class ClassInfo(BaseModel):
    """Extracted Python class definition including inheritance and methods."""

    name: str
    qualified_name: str
    parent_module: str
    parent_class: str | None = None
    is_nested: bool = False
    base_classes: list[str] = Field(default_factory=list)
    decorators: list[str] = Field(default_factory=list)
    docstring: str | None = None
    start_line: int = Field(..., ge=1)
    end_line: int = Field(..., ge=1)
    line_count: int = Field(..., ge=1)
    methods: list[MethodInfo] = Field(default_factory=list)
    constructor: ConstructorInfo | None = None
    assignments: list[VariableAssignmentInfo] = Field(default_factory=list)
    nested_classes: list[str] = Field(default_factory=list)


class FileAnalysisError(BaseModel):
    """Error metadata recorded when an individual Python file fails AST analysis."""

    file_path: str
    error_category: str
    message: str
    line_number: int | None = None


class ModuleAnalysis(BaseModel):
    """Complete AST structural analysis for a single Python module file."""

    file_path: str
    module_name: str
    status: Literal["completed", "failed", "skipped"]
    docstring: str | None = None
    total_lines: int = Field(default=0, ge=0)
    non_empty_lines: int = Field(default=0, ge=0)
    comment_lines: int = Field(default=0, ge=0)
    total_functions: int = Field(default=0, ge=0)
    total_classes: int = Field(default=0, ge=0)
    total_methods: int = Field(default=0, ge=0)
    total_imports: int = Field(default=0, ge=0)
    total_function_calls: int = Field(default=0, ge=0)
    functions: list[FunctionInfo] = Field(default_factory=list)
    classes: list[ClassInfo] = Field(default_factory=list)
    imports: list[ImportInfo] = Field(default_factory=list)
    function_calls: list[FunctionCallInfo] = Field(default_factory=list)
    assignments: list[VariableAssignmentInfo] = Field(default_factory=list)
    error: FileAnalysisError | None = None


class AnalysisSummary(BaseModel):
    """Execution summary for repository-wide AST analysis."""

    status: Literal["completed", "completed_with_errors"]
    analyzed_at: datetime
    total_files: int = Field(..., ge=0)
    analyzed_files: int = Field(..., ge=0)
    failed_files: int = Field(..., ge=0)
    skipped_files: int = Field(..., ge=0)


class AnalysisStatistics(BaseModel):
    """Aggregated structural statistics across all analyzed Python modules.

    Note: `total_functions` includes both module-level and nested functions
    (excluding class methods, which are counted separately in `total_methods`).
    `total_classes` includes both top-level and nested classes.
    """

    total_functions: int = Field(default=0, ge=0)
    total_nested_functions: int = Field(default=0, ge=0)
    total_classes: int = Field(default=0, ge=0)
    total_nested_classes: int = Field(default=0, ge=0)
    total_methods: int = Field(default=0, ge=0)
    total_async_functions: int = Field(default=0, ge=0)
    total_imports: int = Field(default=0, ge=0)
    total_function_calls: int = Field(default=0, ge=0)
    total_decorated_functions_and_methods: int = Field(default=0, ge=0)
    total_inheritance_declarations: int = Field(default=0, ge=0)
    total_base_class_references: int = Field(default=0, ge=0)
    includes_nested_definitions: bool = True


class RepositoryAnalysisResponse(BaseModel):
    """Complete persisted AST analysis report for an ingested repository."""

    repository_id: str
    analysis: AnalysisSummary
    statistics: AnalysisStatistics
    modules: list[ModuleAnalysis] = Field(default_factory=list)
    errors: list[FileAnalysisError] = Field(default_factory=list)
