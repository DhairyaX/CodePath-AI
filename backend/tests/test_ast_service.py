"""Unit tests for the Python AST static analysis engine."""

from pathlib import Path

from app.services.ast_service import (
    analyze_python_file,
    analyze_python_source,
    module_name_from_path,
)


def test_module_name_from_path() -> None:
    assert module_name_from_path("main.py") == "main"
    assert module_name_from_path("src/requests/api.py") == "src.requests.api"
    assert module_name_from_path("src/requests/__init__.py") == "src.requests"


def test_simple_and_async_function_with_parameters_annotations_docstrings_and_decorators() -> None:
    source = '''"""Module overview."""

@cache_result(ttl=60)
def compute(
    pos_only: int,
    /,
    regular: str,
    with_default: int = 42,
    *args: str,
    kw_req: bool,
    kw_opt: float = 1.5,
    **kwargs: object,
) -> dict[str, int]:
    """Compute a mapping."""
    helper()
    return {"val": with_default}


async def fetch_async(url: str) -> str:
    """Fetch asynchronously."""
    await client.get(url)
    return url
'''
    mod = analyze_python_source(source, file_path="app/utils.py")

    assert mod.status == "completed"
    assert mod.module_name == "app.utils"
    assert mod.docstring == "Module overview."
    assert mod.total_functions == 2
    assert mod.total_classes == 0

    fn = mod.functions[0]
    assert fn.name == "compute"
    assert fn.qualified_name == "app.utils.compute"
    assert fn.parent_module == "app.utils"
    assert fn.parent_class is None
    assert fn.function_type == "regular"
    assert fn.docstring == "Compute a mapping."
    assert fn.return_annotation == "dict[str, int]"
    assert fn.decorators == ["cache_result(ttl=60)"]
    assert fn.start_line == 4
    assert fn.end_line == 16
    assert fn.line_count == fn.end_line - fn.start_line + 1

    params = fn.parameters
    assert [p.name for p in params.positional_only] == ["pos_only"]
    assert params.positional_only[0].annotation == "int"
    assert params.positional_only[0].default is None

    assert [p.name for p in params.positional] == ["regular", "with_default"]
    assert params.positional[0].default is None
    assert params.positional[1].default == "42"

    assert params.var_positional is not None
    assert params.var_positional.name == "args"
    assert params.var_positional.annotation == "str"

    assert [p.name for p in params.keyword_only] == ["kw_req", "kw_opt"]
    assert params.keyword_only[0].default is None
    assert params.keyword_only[1].default == "1.5"

    assert params.var_keyword is not None
    assert params.var_keyword.name == "kwargs"
    assert params.var_keyword.annotation == "object"

    assert [c.qualified_name for c in fn.calls] == ["helper"]

    async_fn = mod.functions[1]
    assert async_fn.name == "fetch_async"
    assert async_fn.function_type == "async"
    assert async_fn.docstring == "Fetch asynchronously."
    assert async_fn.return_annotation == "str"
    assert [c.qualified_name for c in async_fn.calls] == ["client.get"]


def test_class_methods_inheritance_decorators_constructor_and_nested_class() -> None:
    source = '''
@dataclass
class BaseService:
    """Base service class."""
    version: int = 1


class UserService(BaseService, Mixin):
    """Manage user workflows."""

    DEFAULT_ROLE = "member"

    def __init__(self, db_client) -> None:
        """Initialize service."""
        self.db = db_client
        self.active = True

    def get_user(self, user_id: int) -> dict:
        return self.db.find(user_id)

    @staticmethod
    def normalize(email: str) -> str:
        return email.strip()

    @classmethod
    def from_config(cls, cfg: dict) -> "UserService":
        return cls(cfg)

    @property
    def is_ready(self) -> bool:
        return self.active

    @custom_trace
    async def authenticate(self, token: str) -> bool:
        return await verify_token(token)

    class Meta:
        """Nested metadata class."""
        table = "users"
'''
    mod = analyze_python_source(source, file_path="services/user.py")

    assert mod.status == "completed"
    # Only module-level/nested functions belong in mod.functions, NOT class methods
    assert mod.total_functions == 0
    assert mod.total_classes == 3  # BaseService, UserService, UserService.Meta
    assert mod.total_methods == 6

    base_cls = mod.classes[0]
    assert base_cls.name == "BaseService"
    assert base_cls.decorators == ["dataclass"]
    assert base_cls.docstring == "Base service class."
    assert base_cls.base_classes == []

    user_cls = mod.classes[1]
    assert user_cls.name == "UserService"
    assert user_cls.qualified_name == "services.user.UserService"
    assert user_cls.base_classes == ["BaseService", "Mixin"]
    assert user_cls.docstring == "Manage user workflows."
    assert user_cls.is_nested is False
    assert user_cls.nested_classes == ["services.user.UserService.Meta"]

    # Constructor check
    assert user_cls.constructor is not None
    assert user_cls.constructor.exists is True
    assert user_cls.constructor.docstring == "Initialize service."
    assert user_cls.constructor.assigned_attributes == ["self.db", "self.active"]

    # Class-level assignment check
    assert [a.name for a in user_cls.assignments] == ["DEFAULT_ROLE"]
    assert user_cls.assignments[0].scope == "class"
    assert user_cls.assignments[0].value_type == "str"

    # Method types check (including non-special custom decorator @custom_trace)
    methods_by_name = {m.name: m for m in user_cls.methods}
    assert methods_by_name["get_user"].method_type == "instance"
    assert methods_by_name["normalize"].method_type == "staticmethod"
    assert methods_by_name["from_config"].method_type == "classmethod"
    assert methods_by_name["is_ready"].method_type == "property"
    assert methods_by_name["authenticate"].method_type == "async_instance"
    assert methods_by_name["authenticate"].decorators == ["custom_trace"]
    assert methods_by_name["authenticate"].is_async is True

    # Nested class check (classes are sorted by source start_line)
    meta_cls = mod.classes[2]
    assert meta_cls.name == "Meta"
    assert meta_cls.is_nested is True
    assert meta_cls.parent_class == "services.user.UserService"
    assert meta_cls.docstring == "Nested metadata class."


def test_nested_function_extraction_without_confusing_scopes() -> None:
    source = '''
def outer(x: int) -> int:
    local_var = 10

    def inner(y: int) -> int:
        inner_var = "hi"
        return helper(y)

    return inner(x)
'''
    mod = analyze_python_source(source, file_path="nested.py")

    assert mod.total_functions == 2
    outer_fn, inner_fn = mod.functions
    assert outer_fn.name == "outer"
    assert outer_fn.is_nested is False
    assert outer_fn.nested_functions == ["nested.outer.inner"]
    assert [c.qualified_name for c in outer_fn.calls] == ["inner"]
    assert [a.name for a in outer_fn.assignments] == ["local_var"]

    assert inner_fn.name == "inner"
    assert inner_fn.qualified_name == "nested.outer.inner"
    assert inner_fn.is_nested is True
    assert inner_fn.parent_function == "nested.outer"
    assert [c.qualified_name for c in inner_fn.calls] == ["helper"]
    assert [a.name for a in inner_fn.assignments] == ["inner_var"]


def test_imports_aliases_and_relative_imports() -> None:
    source = '''
import os
import numpy as np
from fastapi import FastAPI, HTTPException as HttpErr
from .services import example
from ..utils import helper
'''
    mod = analyze_python_source(source, file_path="pkg/app.py")

    assert mod.total_imports == 5
    imp0, imp1, imp2, imp3, imp4 = mod.imports

    assert imp0.type == "import"
    assert imp0.names[0].name == "os"
    assert imp0.names[0].alias is None
    assert imp0.level == 0

    assert imp1.type == "import"
    assert imp1.names[0].name == "numpy"
    assert imp1.names[0].alias == "np"

    assert imp2.type == "from_import"
    assert imp2.module == "fastapi"
    assert [(n.name, n.alias) for n in imp2.names] == [
        ("FastAPI", None),
        ("HTTPException", "HttpErr"),
    ]

    assert imp3.type == "from_import"
    assert imp3.module == "services"
    assert imp3.level == 1
    assert imp3.names[0].name == "example"

    assert imp4.type == "from_import"
    assert imp4.module == "utils"
    assert imp4.level == 2
    assert imp4.names[0].name == "helper"


def test_function_calls_and_variable_assignments() -> None:
    source = '''
# Top-level config
TIMEOUT: int = 30
ITEMS = [1, 2, 3]
client = create_client()

class Handler:
    def process(self):
        get_user()
        database.find()
        self.authenticate()
        requests.get("https://example.com")
        super().run()
        get_factory()()
'''
    mod = analyze_python_source(source, file_path="calls.py")

    assert mod.comment_lines == 1
    assert [(a.name, a.scope, a.value_type) for a in mod.assignments] == [
        ("TIMEOUT", "module", "int"),
        ("ITEMS", "module", "list"),
        ("client", "module", "call:create_client"),
    ]

    call_pairs = [(c.qualified_name, c.call_type, c.parent_function) for c in mod.function_calls]
    assert ("create_client", "function_call", None) in call_pairs
    assert ("get_user", "function_call", "calls.Handler.process") in call_pairs
    assert ("database.find", "attribute_call", "calls.Handler.process") in call_pairs
    assert ("self.authenticate", "self_method_call", "calls.Handler.process") in call_pairs
    assert ("requests.get", "attribute_call", "calls.Handler.process") in call_pairs
    assert ("super().run", "super_call", "calls.Handler.process") in call_pairs
    assert (None, "dynamic_call", "calls.Handler.process") in call_pairs


def test_syntax_error_and_empty_file_handling(tmp_path: Path) -> None:
    bad_file = tmp_path / "broken.py"
    bad_file.write_text("def broken(:\n    pass\n", encoding="utf-8")

    bad_mod = analyze_python_file(bad_file, relative_path="broken.py")
    assert bad_mod.status == "failed"
    assert bad_mod.error is not None
    assert bad_mod.error.error_category == "syntax_error"
    assert bad_mod.error.line_number == 1

    empty_file = tmp_path / "__init__.py"
    empty_file.write_text("", encoding="utf-8")

    empty_mod = analyze_python_file(empty_file, relative_path="pkg/__init__.py")
    assert empty_mod.status == "completed"
    assert empty_mod.module_name == "pkg"
    assert empty_mod.total_functions == 0
    assert empty_mod.total_classes == 0
    assert empty_mod.error is None
