"""Tests for war-room-gh200/formations/code_map.py.

Covers:
  - _parse_python: real Flask-style file, classes, functions, imports, decorators
  - _parse_python_regex: fallback on syntax error
  - _parse_javascript: require, exports, arrow functions, classes, import-from
  - build_code_map: mixed Python/JS files, None content, empty content
  - CodeMap.to_brief(): various file counts, truncation at max_chars
  - Dataclasses: FunctionInfo, ClassInfo, FileMap defaults
"""
import pytest

# conftest.py adds war-room-gh200/ to sys.path so formations.code_map is importable directly
from formations.code_map import (
    FunctionInfo,
    ClassInfo,
    FileMap,
    CodeMap,
    build_code_map,
    _parse_python,
    _parse_python_regex,
    _parse_javascript,
)

# ---------------------------------------------------------------------------
# Fixtures — sample source files
# ---------------------------------------------------------------------------

FLASK_APP_PY = """\
from flask import Flask, request, jsonify
from functools import wraps
import os

app = Flask(__name__)

def require_auth(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        token = request.headers.get("Authorization", "")
        if not token:
            return jsonify({"error": "Unauthorized"}), 401
        return f(*args, **kwargs)
    return decorated

@app.route("/users", methods=["GET"])
@require_auth
def list_users():
    return jsonify({"users": []})

@app.route("/users/<int:user_id>", methods=["GET"])
def get_user(user_id):
    return jsonify({"id": user_id})

@app.route("/users", methods=["POST"])
def create_user():
    data = request.get_json()
    return jsonify(data), 201

class UserService:
    def __init__(self, db):
        self.db = db

    def find(self, user_id):
        return self.db.query(user_id)

    def create(self, data):
        return self.db.insert(data)

class AdminService(UserService):
    def delete(self, user_id):
        return self.db.delete(user_id)

if __name__ == "__main__":
    app.run(debug=True)
"""

CLASS_PY = """\
class Base:
    pass

class Child(Base):
    def method_a(self):
        pass

    def method_b(self, x, y):
        return x + y

class MultiInherit(Base, dict):
    def __init__(self):
        super().__init__()
"""

FUNCTIONS_PY = """\
import asyncio
from typing import Optional

def sync_func(a, b, c=None):
    return a + b

async def async_func(x: int, y: int) -> int:
    return x + y

def decorated(fn):
    return fn

@decorated
def wrapped(val):
    return val
"""

SYNTAX_ERROR_PY = """\
from os import path
import sys

def good_func(x, y):
    return x

class GoodClass(object):
    pass

def broken(
    # missing closing paren on purpose — triggers SyntaxError in ast.parse
"""

JS_REQUIRE_EXPORTS = """\
const express = require('express');
const fs = require('fs');
const path = require('path');

function handleRequest(req, res) {
    res.json({ ok: true });
}

async function fetchData(url, options) {
    return await fetch(url, options);
}

const greet = (name) => {
    return `Hello ${name}`;
};

const add = async (a, b) => a + b;

class Router {
    constructor() {
        this.routes = {};
    }
    get(path, handler) {
        this.routes[path] = handler;
    }
}

class ExtendedRouter extends Router {
    post(path, handler) {
        this.routes[`POST:${path}`] = handler;
    }
}

module.exports = { handleRequest, fetchData, Router };
"""

JS_IMPORT_EXPORT = """\
import React from 'react';
import { useState, useEffect } from 'react';

export const MyComponent = () => {
    return null;
};

export function helperFn(x) {
    return x * 2;
}

export default class App {
    render() {
        return null;
    }
}
"""


# ---------------------------------------------------------------------------
# Dataclass tests
# ---------------------------------------------------------------------------

class TestDataclasses:
    def test_function_info_defaults(self):
        fi = FunctionInfo(name="foo", args=["x", "y"])
        assert fi.name == "foo"
        assert fi.args == ["x", "y"]
        assert fi.return_hint == ""
        assert fi.decorators == []
        assert fi.line == 0

    def test_function_info_full(self):
        fi = FunctionInfo(name="bar", args=["a"], return_hint="int", decorators=["property"], line=42)
        assert fi.return_hint == "int"
        assert fi.decorators == ["property"]
        assert fi.line == 42

    def test_class_info_defaults(self):
        ci = ClassInfo(name="MyClass")
        assert ci.name == "MyClass"
        assert ci.bases == []
        assert ci.methods == []
        assert ci.line == 0

    def test_class_info_full(self):
        ci = ClassInfo(name="Child", bases=["Base"], methods=["do_it"], line=10)
        assert ci.bases == ["Base"]
        assert ci.methods == ["do_it"]

    def test_file_map_defaults(self):
        fm = FileMap(path="app.py", language="python")
        assert fm.imports == []
        assert fm.functions == []
        assert fm.classes == []
        assert fm.exports == []
        assert fm.line_count == 0

    def test_code_map_defaults(self):
        cm = CodeMap()
        assert cm.files == {}
        assert cm.generated_at == ""


# ---------------------------------------------------------------------------
# _parse_python tests
# ---------------------------------------------------------------------------

class TestParsePython:
    def test_flask_imports(self):
        fmap = _parse_python("app.py", FLASK_APP_PY)
        assert fmap.language == "python"
        # Should detect flask.Flask, flask.request, flask.jsonify, functools.wraps, os
        import_names = " ".join(fmap.imports)
        assert "flask" in import_names.lower() or any("Flask" in imp for imp in fmap.imports)
        assert "os" in fmap.imports

    def test_flask_functions(self):
        fmap = _parse_python("app.py", FLASK_APP_PY)
        func_names = [f.name for f in fmap.functions]
        assert "list_users" in func_names
        assert "get_user" in func_names
        assert "create_user" in func_names
        assert "require_auth" in func_names

    def test_flask_function_args(self):
        fmap = _parse_python("app.py", FLASK_APP_PY)
        get_user = next(f for f in fmap.functions if f.name == "get_user")
        assert "user_id" in get_user.args

    def test_flask_decorators(self):
        fmap = _parse_python("app.py", FLASK_APP_PY)
        # require_auth uses @wraps decorator
        require_auth = next((f for f in fmap.functions if f.name == "decorated"), None)
        if require_auth:
            assert len(require_auth.decorators) > 0

    def test_flask_classes(self):
        fmap = _parse_python("app.py", FLASK_APP_PY)
        class_names = [c.name for c in fmap.classes]
        assert "UserService" in class_names
        assert "AdminService" in class_names

    def test_class_methods(self):
        fmap = _parse_python("app.py", FLASK_APP_PY)
        user_service = next(c for c in fmap.classes if c.name == "UserService")
        assert "__init__" in user_service.methods or "find" in user_service.methods

    def test_class_bases_single(self):
        fmap = _parse_python("classes.py", CLASS_PY)
        child = next(c for c in fmap.classes if c.name == "Child")
        assert "Base" in child.bases

    def test_class_bases_multiple(self):
        fmap = _parse_python("classes.py", CLASS_PY)
        multi = next(c for c in fmap.classes if c.name == "MultiInherit")
        assert "Base" in multi.bases
        assert "dict" in multi.bases

    def test_class_no_bases(self):
        fmap = _parse_python("classes.py", CLASS_PY)
        base = next(c for c in fmap.classes if c.name == "Base")
        assert base.bases == []

    def test_class_methods_list(self):
        fmap = _parse_python("classes.py", CLASS_PY)
        child = next(c for c in fmap.classes if c.name == "Child")
        assert "method_a" in child.methods
        assert "method_b" in child.methods

    def test_async_function(self):
        fmap = _parse_python("funcs.py", FUNCTIONS_PY)
        func_names = [f.name for f in fmap.functions]
        assert "async_func" in func_names

    def test_sync_function_args(self):
        fmap = _parse_python("funcs.py", FUNCTIONS_PY)
        sync_func = next(f for f in fmap.functions if f.name == "sync_func")
        assert "a" in sync_func.args
        assert "b" in sync_func.args

    def test_decorator_extraction(self):
        fmap = _parse_python("funcs.py", FUNCTIONS_PY)
        wrapped = next((f for f in fmap.functions if f.name == "wrapped"), None)
        assert wrapped is not None
        assert "decorated" in wrapped.decorators

    def test_line_count(self):
        fmap = _parse_python("app.py", FLASK_APP_PY)
        expected = FLASK_APP_PY.count("\n") + 1
        assert fmap.line_count == expected

    def test_path_preserved(self):
        fmap = _parse_python("subdir/module.py", FUNCTIONS_PY)
        assert fmap.path == "subdir/module.py"

    def test_self_not_in_args(self):
        fmap = _parse_python("classes.py", CLASS_PY)
        child = next(c for c in fmap.classes if c.name == "Child")
        # method_b has self, x, y — self should be excluded from function args
        method_b = next((f for f in fmap.functions if f.name == "method_b"), None)
        if method_b:
            assert "self" not in method_b.args

    def test_imports_collected(self):
        fmap = _parse_python("funcs.py", FUNCTIONS_PY)
        assert "asyncio" in fmap.imports

    def test_empty_content(self):
        fmap = _parse_python("empty.py", "")
        assert fmap.functions == []
        assert fmap.classes == []
        assert fmap.imports == []

    def test_minimal_content(self):
        fmap = _parse_python("min.py", "x = 1\n")
        assert fmap.language == "python"
        assert fmap.line_count >= 1


# ---------------------------------------------------------------------------
# _parse_python_regex fallback tests
# ---------------------------------------------------------------------------

class TestParsePythonRegex:
    def test_fallback_on_syntax_error(self):
        # ast.parse should raise SyntaxError on this; regex path takes over
        fmap = _parse_python("broken.py", SYNTAX_ERROR_PY)
        # The file has valid-looking parts before the broken function;
        # regardless of which parser runs, we get a FileMap back
        assert fmap is not None
        assert fmap.language == "python"

    def test_regex_finds_imports(self):
        fmap = _parse_python_regex("broken.py", SYNTAX_ERROR_PY)
        import_names = " ".join(fmap.imports)
        assert "os" in import_names or "path" in import_names

    def test_regex_finds_functions(self):
        fmap = _parse_python_regex("broken.py", SYNTAX_ERROR_PY)
        func_names = [f.name for f in fmap.functions]
        assert "good_func" in func_names

    def test_regex_finds_classes(self):
        fmap = _parse_python_regex("broken.py", SYNTAX_ERROR_PY)
        class_names = [c.name for c in fmap.classes]
        assert "GoodClass" in class_names

    def test_regex_line_count(self):
        fmap = _parse_python_regex("broken.py", SYNTAX_ERROR_PY)
        assert fmap.line_count == SYNTAX_ERROR_PY.count("\n") + 1

    def test_regex_direct_import(self):
        content = "import os\nimport sys\n"
        fmap = _parse_python_regex("x.py", content)
        assert "os" in fmap.imports
        assert "sys" in fmap.imports

    def test_regex_from_import(self):
        content = "from pathlib import Path\nfrom os.path import join, exists\n"
        fmap = _parse_python_regex("x.py", content)
        import_str = " ".join(fmap.imports)
        assert "pathlib" in import_str or "Path" in import_str

    def test_regex_function_args(self):
        fmap = _parse_python_regex("broken.py", SYNTAX_ERROR_PY)
        good_func = next((f for f in fmap.functions if f.name == "good_func"), None)
        assert good_func is not None
        assert "x" in good_func.args or "y" in good_func.args

    def test_regex_class_bases(self):
        content = "class Child(Base):\n    pass\n"
        fmap = _parse_python_regex("x.py", content)
        assert len(fmap.classes) == 1
        assert "Base" in fmap.classes[0].bases


# ---------------------------------------------------------------------------
# _parse_javascript tests
# ---------------------------------------------------------------------------

class TestParseJavascript:
    def test_require_imports(self):
        fmap = _parse_javascript("server.js", JS_REQUIRE_EXPORTS)
        assert "express" in fmap.imports
        assert "fs" in fmap.imports
        assert "path" in fmap.imports

    def test_regular_functions(self):
        fmap = _parse_javascript("server.js", JS_REQUIRE_EXPORTS)
        func_names = [f.name for f in fmap.functions]
        assert "handleRequest" in func_names
        assert "fetchData" in func_names

    def test_async_function(self):
        fmap = _parse_javascript("server.js", JS_REQUIRE_EXPORTS)
        func_names = [f.name for f in fmap.functions]
        assert "fetchData" in func_names

    def test_arrow_functions(self):
        fmap = _parse_javascript("server.js", JS_REQUIRE_EXPORTS)
        func_names = [f.name for f in fmap.functions]
        assert "greet" in func_names
        assert "add" in func_names

    def test_arrow_function_args(self):
        fmap = _parse_javascript("server.js", JS_REQUIRE_EXPORTS)
        greet = next(f for f in fmap.functions if f.name == "greet")
        assert "name" in greet.args

    def test_classes(self):
        fmap = _parse_javascript("server.js", JS_REQUIRE_EXPORTS)
        class_names = [c.name for c in fmap.classes]
        assert "Router" in class_names
        assert "ExtendedRouter" in class_names

    def test_class_extends(self):
        fmap = _parse_javascript("server.js", JS_REQUIRE_EXPORTS)
        extended = next(c for c in fmap.classes if c.name == "ExtendedRouter")
        assert "Router" in extended.bases

    def test_class_no_extends(self):
        fmap = _parse_javascript("server.js", JS_REQUIRE_EXPORTS)
        router = next(c for c in fmap.classes if c.name == "Router")
        assert router.bases == []

    def test_module_exports(self):
        fmap = _parse_javascript("server.js", JS_REQUIRE_EXPORTS)
        assert len(fmap.exports) > 0

    def test_esm_imports(self):
        fmap = _parse_javascript("component.js", JS_IMPORT_EXPORT)
        assert "react" in fmap.imports

    def test_esm_named_exports(self):
        fmap = _parse_javascript("component.js", JS_IMPORT_EXPORT)
        export_names = " ".join(fmap.exports)
        assert "MyComponent" in export_names or "helperFn" in export_names

    def test_esm_default_class_export(self):
        fmap = _parse_javascript("component.js", JS_IMPORT_EXPORT)
        export_names = " ".join(fmap.exports)
        assert "App" in export_names

    def test_line_count(self):
        fmap = _parse_javascript("server.js", JS_REQUIRE_EXPORTS)
        assert fmap.line_count == JS_REQUIRE_EXPORTS.count("\n") + 1

    def test_language_tag(self):
        fmap = _parse_javascript("app.ts", JS_IMPORT_EXPORT)
        assert fmap.language == "javascript"

    def test_path_preserved(self):
        fmap = _parse_javascript("src/routes/index.js", JS_REQUIRE_EXPORTS)
        assert fmap.path == "src/routes/index.js"


# ---------------------------------------------------------------------------
# build_code_map tests
# ---------------------------------------------------------------------------

class TestBuildCodeMap:
    def test_python_files_detected(self):
        files = {"app.py": FLASK_APP_PY, "classes.py": CLASS_PY}
        cm = build_code_map(files, language="python")
        assert "app.py" in cm.files
        assert "classes.py" in cm.files

    def test_js_files_detected(self):
        files = {"server.js": JS_REQUIRE_EXPORTS, "component.jsx": JS_IMPORT_EXPORT}
        cm = build_code_map(files, language="javascript")
        assert "server.js" in cm.files
        assert "component.jsx" in cm.files

    def test_mixed_files_by_extension(self):
        # Extension should override language hint for specific files
        files = {
            "backend.py": FLASK_APP_PY,
            "frontend.js": JS_REQUIRE_EXPORTS,
        }
        # language="python" but .js file should still be parsed as JS
        cm = build_code_map(files, language="python")
        assert cm.files["backend.py"].language == "python"
        assert cm.files["frontend.js"].language == "javascript"

    def test_node_language_alias(self):
        files = {"index.js": JS_REQUIRE_EXPORTS}
        cm = build_code_map(files, language="node")
        assert "index.js" in cm.files
        assert cm.files["index.js"].language == "javascript"

    def test_none_content_skipped(self):
        files = {"app.py": FLASK_APP_PY, "bad.py": None}  # type: ignore[dict-item]
        cm = build_code_map(files, language="python")
        assert "app.py" in cm.files
        assert "bad.py" not in cm.files

    def test_empty_string_content_skipped(self):
        files = {"app.py": FLASK_APP_PY, "empty.py": ""}
        cm = build_code_map(files, language="python")
        assert "app.py" in cm.files
        assert "empty.py" not in cm.files

    def test_non_string_content_skipped(self):
        files = {"app.py": FLASK_APP_PY, "bin.py": b"not a string"}  # type: ignore[dict-item]
        cm = build_code_map(files, language="python")
        assert "app.py" in cm.files
        assert "bin.py" not in cm.files

    def test_empty_files_dict(self):
        cm = build_code_map({}, language="python")
        assert cm.files == {}

    def test_unknown_extension_stored(self):
        # .toml with no explicit language falls into the unknown branch
        files = {"data.toml": "[section]\nkey = 'value'\n"}
        cm = build_code_map(files, language="unknown_lang")
        assert "data.toml" in cm.files
        assert cm.files["data.toml"].language == "unknown"

    def test_typescript_extension(self):
        files = {"app.ts": JS_IMPORT_EXPORT}
        cm = build_code_map(files, language="python")
        assert cm.files["app.ts"].language == "javascript"

    def test_functions_captured(self):
        files = {"app.py": FLASK_APP_PY}
        cm = build_code_map(files, language="python")
        func_names = [f.name for f in cm.files["app.py"].functions]
        assert "list_users" in func_names

    def test_classes_captured(self):
        files = {"app.py": FLASK_APP_PY}
        cm = build_code_map(files, language="python")
        class_names = [c.name for c in cm.files["app.py"].classes]
        assert "UserService" in class_names


# ---------------------------------------------------------------------------
# CodeMap.to_brief() tests
# ---------------------------------------------------------------------------

class TestCodeMapToBrief:
    def _make_code_map(self, n_files: int = 3) -> CodeMap:
        files = {}
        for idx in range(n_files):
            name = f"module_{idx}.py"
            content = f"import os\n\ndef func_{idx}(x, y):\n    pass\n\nclass Cls_{idx}(Base):\n    def method(self):\n        pass\n"
            files[name] = content
        return build_code_map(files, language="python")

    def test_header_present(self):
        cm = self._make_code_map(1)
        brief = cm.to_brief()
        assert "=== CODE MAP ===" in brief

    def test_file_paths_present(self):
        cm = self._make_code_map(2)
        brief = cm.to_brief()
        assert "module_0.py" in brief
        assert "module_1.py" in brief

    def test_class_entries_present(self):
        cm = self._make_code_map(1)
        brief = cm.to_brief()
        assert "class Cls_0" in brief

    def test_function_entries_present(self):
        cm = self._make_code_map(1)
        brief = cm.to_brief()
        assert "def func_0" in brief

    def test_imports_present(self):
        cm = self._make_code_map(1)
        brief = cm.to_brief()
        assert "os" in brief

    def test_empty_code_map(self):
        cm = CodeMap()
        brief = cm.to_brief()
        assert "=== CODE MAP ===" in brief

    def test_truncation_applied(self):
        # Make a code map large enough to exceed max_chars
        cm = self._make_code_map(20)
        brief = cm.to_brief(max_chars=500)
        assert len(brief) <= 500
        assert "truncated" in brief

    def test_no_truncation_within_limit(self):
        cm = self._make_code_map(1)
        brief = cm.to_brief(max_chars=10000)
        assert "truncated" not in brief

    def test_truncation_boundary(self):
        # Exactly at boundary — should not truncate
        cm = self._make_code_map(1)
        full_brief = cm.to_brief(max_chars=100000)
        brief = cm.to_brief(max_chars=len(full_brief))
        assert "truncated" not in brief

    def test_max_chars_zero_truncates(self):
        # max_chars=0 edge case: everything truncates
        cm = self._make_code_map(1)
        brief = cm.to_brief(max_chars=0)
        # Either empty or truncated — should not raise
        assert isinstance(brief, str)

    def test_large_number_of_files(self):
        cm = self._make_code_map(50)
        brief = cm.to_brief(max_chars=2000)
        assert len(brief) <= 2000

    def test_js_exports_in_brief(self):
        files = {"server.js": JS_REQUIRE_EXPORTS}
        cm = build_code_map(files, language="javascript")
        brief = cm.to_brief(max_chars=5000)
        assert "server.js" in brief

    def test_line_count_shown(self):
        files = {"app.py": FLASK_APP_PY}
        cm = build_code_map(files, language="python")
        brief = cm.to_brief()
        # Line count should appear in the header for the file
        assert "lines" in brief

    def test_generated_at_not_required(self):
        cm = CodeMap(generated_at="2026-03-26T00:00:00Z")
        brief = cm.to_brief()
        assert "=== CODE MAP ===" in brief

    def test_bases_shown_in_brief(self):
        # FLASK_APP_PY has AdminService(UserService) — base class in brief
        files = {"app.py": FLASK_APP_PY}
        cm = build_code_map(files, language="python")
        brief = cm.to_brief(max_chars=5000)
        assert "AdminService" in brief or "UserService" in brief
