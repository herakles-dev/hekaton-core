"""Dependency extractor — parses imports from source files.

Supports Python (AST-based) and JavaScript/TypeScript (regex-based).
Emits dependency edges to ProjectStore for the file dependency graph.

Usage:
    extractor = DependencyExtractor(project_store)
    deps = extractor.extract_from_files(project_id, {"src/app.py": code, "src/routes.py": code})
    # Automatically writes to project_store.file_dependencies table
"""

from __future__ import annotations

import ast
import hashlib
import logging
import re
from pathlib import PurePosixPath
from typing import Optional

logger = logging.getLogger(__name__)

# Python stdlib modules (top-level only, covers most common ones)
_PYTHON_STDLIB = {
    "abc", "argparse", "ast", "asyncio", "base64", "collections", "contextlib",
    "copy", "csv", "dataclasses", "datetime", "decimal", "enum", "functools",
    "glob", "hashlib", "html", "http", "importlib", "inspect", "io", "itertools",
    "json", "logging", "math", "operator", "os", "pathlib", "pickle", "platform",
    "pprint", "queue", "random", "re", "secrets", "shutil", "signal", "socket",
    "sqlite3", "string", "struct", "subprocess", "sys", "tempfile", "textwrap",
    "threading", "time", "timeit", "traceback", "typing", "unittest", "urllib",
    "uuid", "warnings", "xml", "zipfile",
}

# Node.js built-in modules
_NODE_BUILTINS = {
    "assert", "buffer", "child_process", "cluster", "console", "constants",
    "crypto", "dgram", "dns", "domain", "events", "fs", "http", "https",
    "module", "net", "os", "path", "process", "querystring", "readline",
    "repl", "stream", "string_decoder", "timers", "tls", "tty", "url",
    "util", "v8", "vm", "worker_threads", "zlib",
}


class DependencyExtractor:
    """Extract import/require dependencies from source files."""

    def __init__(self, project_store=None):
        self.project_store = project_store

    def extract_from_files(
        self,
        project_id: str,
        files: dict[str, str],
        language: str = "python",
    ) -> list[dict]:
        """Extract dependencies from multiple files and persist them.

        Args:
            project_id: Project identifier
            files: {relative_path: content} mapping
            language: "python" or "javascript"/"typescript"

        Returns:
            List of dependency dicts: {source, target, type, import_name, is_external}
        """
        all_deps = []
        project_files = set(files.keys())

        for file_path, content in files.items():
            if not content or not content.strip():
                continue

            if language == "python":
                deps = self._extract_python(file_path, content, project_files)
            elif language in ("javascript", "typescript", "node"):
                deps = self._extract_javascript(file_path, content, project_files)
            else:
                continue

            all_deps.extend(deps)

        # Persist to project store if available
        if self.project_store:
            for dep in all_deps:
                try:
                    self.project_store.write_dependency(
                        project_id=project_id,
                        source_file=dep["source"],
                        target_file=dep["target"],
                        dependency_type=dep["type"],
                        import_name=dep["import_name"],
                        is_external=dep["is_external"],
                    )
                except Exception as e:
                    logger.warning("Failed to write dependency %s -> %s: %s",
                                   dep["source"], dep["target"], e)

            # Also persist file metadata
            for file_path, content in files.items():
                file_type = self._classify_file(file_path)
                line_count = content.count("\n") + 1
                content_hash = hashlib.sha256(content.encode()).hexdigest()[:16]
                try:
                    self.project_store.write_file(
                        project_id=project_id,
                        file_path=file_path,
                        file_type=file_type,
                        language=language,
                        line_count=line_count,
                        content_hash=content_hash,
                    )
                except Exception as e:
                    logger.warning("Failed to write file metadata %s: %s", file_path, e)

        return all_deps

    def _extract_python(
        self, file_path: str, content: str, project_files: set[str]
    ) -> list[dict]:
        """Extract Python imports using AST parsing."""
        deps = []
        try:
            tree = ast.parse(content, filename=file_path)
        except SyntaxError:
            logger.debug("SyntaxError parsing %s — falling back to regex", file_path)
            return self._extract_python_regex(file_path, content, project_files)

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    module = alias.name
                    top_level = module.split(".")[0]
                    is_ext = top_level in _PYTHON_STDLIB or not self._is_local_module(module, project_files)
                    target = self._resolve_python_import(module, file_path, project_files)
                    deps.append({
                        "source": file_path,
                        "target": target,
                        "type": "import",
                        "import_name": module,
                        "is_external": is_ext,
                    })

            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if not module:
                    continue
                top_level = module.split(".")[0]
                is_ext = top_level in _PYTHON_STDLIB or not self._is_local_module(module, project_files)
                target = self._resolve_python_import(module, file_path, project_files)
                deps.append({
                    "source": file_path,
                    "target": target,
                    "type": "from_import",
                    "import_name": module,
                    "is_external": is_ext,
                })

        return deps

    def _extract_python_regex(
        self, file_path: str, content: str, project_files: set[str]
    ) -> list[dict]:
        """Fallback regex-based Python import extraction."""
        deps = []
        for line in content.splitlines():
            line = line.strip()
            m = re.match(r'^import\s+([\w.]+)', line)
            if m:
                module = m.group(1)
                top_level = module.split(".")[0]
                is_ext = top_level in _PYTHON_STDLIB
                deps.append({
                    "source": file_path,
                    "target": module,
                    "type": "import",
                    "import_name": module,
                    "is_external": is_ext,
                })
            m = re.match(r'^from\s+([\w.]+)\s+import', line)
            if m:
                module = m.group(1)
                top_level = module.split(".")[0]
                is_ext = top_level in _PYTHON_STDLIB
                deps.append({
                    "source": file_path,
                    "target": module,
                    "type": "from_import",
                    "import_name": module,
                    "is_external": is_ext,
                })
        return deps

    def _extract_javascript(
        self, file_path: str, content: str, project_files: set[str]
    ) -> list[dict]:
        """Extract JavaScript/TypeScript imports using regex."""
        deps = []

        # ES6 imports: import X from 'module'
        for m in re.finditer(r'''import\s+.*?\s+from\s+['"](.+?)['"]''', content):
            module = m.group(1)
            is_ext = not module.startswith(".") and not module.startswith("/")
            if is_ext and module.split("/")[0] in _NODE_BUILTINS:
                is_ext = True
            target = self._resolve_js_import(module, file_path, project_files)
            deps.append({
                "source": file_path,
                "target": target,
                "type": "import",
                "import_name": module,
                "is_external": is_ext,
            })

        # CommonJS: require('module')
        for m in re.finditer(r'''require\s*\(\s*['"](.+?)['"]\s*\)''', content):
            module = m.group(1)
            is_ext = not module.startswith(".") and not module.startswith("/")
            target = self._resolve_js_import(module, file_path, project_files)
            deps.append({
                "source": file_path,
                "target": target,
                "type": "require",
                "import_name": module,
                "is_external": is_ext,
            })

        return deps

    def _resolve_python_import(
        self, module: str, source_file: str, project_files: set[str]
    ) -> str:
        """Try to resolve a Python module name to a project file path."""
        # Convert dotted module to path: foo.bar -> foo/bar.py or foo/bar/__init__.py
        parts = module.split(".")
        candidates = [
            "/".join(parts) + ".py",
            "/".join(parts) + "/__init__.py",
        ]
        for c in candidates:
            if c in project_files:
                return c
        return module  # Couldn't resolve — return module name as-is

    def _resolve_js_import(
        self, module: str, source_file: str, project_files: set[str]
    ) -> str:
        """Try to resolve a JS import path to a project file."""
        if not module.startswith("."):
            return module  # External package

        source_dir = str(PurePosixPath(source_file).parent)
        resolved = str(PurePosixPath(source_dir) / module)
        # Normalize
        resolved = str(PurePosixPath(resolved))

        # Try extensions
        for ext in ("", ".js", ".ts", ".tsx", ".jsx", "/index.js", "/index.ts"):
            candidate = resolved + ext
            if candidate in project_files:
                return candidate

        return resolved

    def _is_local_module(self, module: str, project_files: set[str]) -> bool:
        """Check if a Python module corresponds to a project file."""
        parts = module.split(".")
        candidates = [
            "/".join(parts) + ".py",
            "/".join(parts) + "/__init__.py",
            parts[0] + ".py",
            parts[0] + "/__init__.py",
        ]
        return any(c in project_files for c in candidates)

    def _classify_file(self, file_path: str) -> str:
        """Classify a file as source, test, config, or docs."""
        path_lower = file_path.lower()
        if "test" in path_lower or path_lower.endswith("_test.py") or path_lower.endswith(".test.js"):
            return "test"
        if path_lower.endswith((".yaml", ".yml", ".toml", ".ini", ".cfg", ".json", ".env")):
            return "config"
        if path_lower.endswith((".md", ".rst", ".txt")) or "readme" in path_lower:
            return "docs"
        return "source"
