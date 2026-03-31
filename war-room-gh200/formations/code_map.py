"""Code map generator — Worker builds a structured project map.

Instead of each agent independently reading project files and guessing
at the structure, the Worker (3B) maintains a structured code map:
  - Import graph: which file imports what
  - Function registry: {file: [(func_name, args, return_hint)]}
  - Class registry: {file: [(class_name, parent, methods)]}
  - Test coverage: which functions have corresponding test functions

The code map is updated after EVERY task commit and injected into
all agent contexts for the next task.

Two modes:
  1. STATIC (no LLM): Parse Python/JS ASTs directly. Fast, accurate, free.
  2. LLM-ASSISTED (Worker model): For complex analysis like "what patterns
     does this codebase use?" that AST parsing can't answer.
"""
import ast
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class FunctionInfo:
    name: str
    args: list[str]
    return_hint: str = ""
    decorators: list[str] = field(default_factory=list)
    line: int = 0


@dataclass
class ClassInfo:
    name: str
    bases: list[str] = field(default_factory=list)
    methods: list[str] = field(default_factory=list)
    line: int = 0


@dataclass
class FileMap:
    path: str
    language: str  # "python" or "javascript"
    imports: list[str] = field(default_factory=list)
    functions: list[FunctionInfo] = field(default_factory=list)
    classes: list[ClassInfo] = field(default_factory=list)
    exports: list[str] = field(default_factory=list)  # JS module.exports
    line_count: int = 0


@dataclass
class CodeMap:
    """Complete project code map."""
    files: dict[str, FileMap] = field(default_factory=dict)
    generated_at: str = ""

    def to_brief(self, max_chars: int = 2000) -> str:
        """Render as a concise text brief for agent context injection."""
        lines = ["=== CODE MAP ==="]
        for path, fmap in sorted(self.files.items()):
            lines.append(f"\n--- {path} ({fmap.line_count} lines) ---")
            if fmap.imports:
                lines.append(f"  imports: {', '.join(fmap.imports[:10])}")
            for cls in fmap.classes:
                methods_str = ', '.join(cls.methods[:5])
                bases_str = f"({', '.join(cls.bases)})" if cls.bases else ""
                lines.append(f"  class {cls.name}{bases_str}: [{methods_str}]")
            for func in fmap.functions:
                args_str = ', '.join(func.args[:5])
                lines.append(f"  def {func.name}({args_str})")
            if fmap.exports:
                lines.append(f"  exports: {', '.join(fmap.exports[:5])}")

        brief = "\n".join(lines)
        if len(brief) > max_chars:
            brief = brief[:max_chars - 30] + "\n... [code map truncated]"
        return brief


def build_code_map(files: dict[str, str], language: str = "python") -> "CodeMap":
    """Build a code map from file contents using AST parsing (no LLM needed).

    Args:
        files: {relative_path: file_content} dict
        language: "python" or "node"/"javascript"

    Returns:
        CodeMap with structured information about all files
    """
    code_map = CodeMap()

    for path, content in files.items():
        if not content or not isinstance(content, str):
            continue

        # Extension wins over language hint: a .js file is always JavaScript
        # even when language="python"; a .py file is always Python.
        if path.endswith((".js", ".ts", ".jsx", ".tsx")):
            fmap = _parse_javascript(path, content)
        elif path.endswith(".py") or language == "python":
            fmap = _parse_python(path, content)
        elif language in ("node", "javascript"):
            fmap = _parse_javascript(path, content)
        else:
            fmap = FileMap(path=path, language="unknown", line_count=content.count("\n") + 1)

        code_map.files[path] = fmap

    return code_map


def _parse_python(path: str, content: str) -> FileMap:
    """Parse Python file using AST."""
    fmap = FileMap(path=path, language="python", line_count=content.count("\n") + 1)

    try:
        tree = ast.parse(content)
    except SyntaxError:
        logger.debug("SyntaxError parsing %s — falling back to regex", path)
        return _parse_python_regex(path, content)

    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    fmap.imports.append(alias.name)
            else:
                module = node.module or ""
                for alias in node.names:
                    fmap.imports.append(f"{module}.{alias.name}" if module else alias.name)

        elif isinstance(node, ast.FunctionDef) or isinstance(node, ast.AsyncFunctionDef):
            # Only top-level and class-level functions
            args = [a.arg for a in node.args.args if a.arg != "self"]
            decorators = [_decorator_name(d) for d in node.decorator_list]
            return_hint = ast.dump(node.returns) if node.returns else ""
            fmap.functions.append(FunctionInfo(
                name=node.name, args=args, return_hint=return_hint,
                decorators=decorators, line=node.lineno,
            ))

        elif isinstance(node, ast.ClassDef):
            bases = [_base_name(b) for b in node.bases]
            methods = [n.name for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
            fmap.classes.append(ClassInfo(
                name=node.name, bases=bases, methods=methods, line=node.lineno,
            ))

    return fmap


def _decorator_name(node) -> str:
    """Extract decorator name from AST node."""
    if isinstance(node, ast.Name):
        return node.id
    elif isinstance(node, ast.Attribute):
        return f"{_decorator_name(node.value)}.{node.attr}"
    elif isinstance(node, ast.Call):
        return _decorator_name(node.func)
    return "?"


def _base_name(node) -> str:
    """Extract base class name from AST node."""
    if isinstance(node, ast.Name):
        return node.id
    elif isinstance(node, ast.Attribute):
        return f"{_base_name(node.value)}.{node.attr}"
    return "?"


def _parse_python_regex(path: str, content: str) -> FileMap:
    """Fallback regex parser for files with syntax errors."""
    fmap = FileMap(path=path, language="python", line_count=content.count("\n") + 1)

    for m in re.finditer(r'^(?:from\s+(\S+)\s+)?import\s+(.+)', content, re.MULTILINE):
        module = m.group(1) or ""
        names = [n.strip().split(" as ")[0] for n in m.group(2).split(",")]
        for name in names:
            fmap.imports.append(f"{module}.{name}" if module else name)

    for m in re.finditer(r'^(?:async\s+)?def\s+(\w+)\(([^)]*)\)', content, re.MULTILINE):
        args = [a.strip().split(":")[0].strip() for a in m.group(2).split(",") if a.strip() and a.strip() != "self"]
        fmap.functions.append(FunctionInfo(name=m.group(1), args=args))

    for m in re.finditer(r'^class\s+(\w+)(?:\(([^)]*)\))?:', content, re.MULTILINE):
        bases = [b.strip() for b in (m.group(2) or "").split(",") if b.strip()]
        fmap.classes.append(ClassInfo(name=m.group(1), bases=bases))

    return fmap


def _parse_javascript(path: str, content: str) -> FileMap:
    """Parse JavaScript/TypeScript file using regex (no JS AST parser in Python)."""
    fmap = FileMap(path=path, language="javascript", line_count=content.count("\n") + 1)

    # Imports: require() and import
    for m in re.finditer(r"(?:const|let|var)\s+\w+\s*=\s*require\(['\"]([^'\"]+)['\"]\)", content):
        fmap.imports.append(m.group(1))
    for m in re.finditer(r"import\s+.+\s+from\s+['\"]([^'\"]+)['\"]", content):
        fmap.imports.append(m.group(1))

    # Functions
    for m in re.finditer(r"(?:async\s+)?function\s+(\w+)\(([^)]*)\)", content):
        args = [a.strip() for a in m.group(2).split(",") if a.strip()]
        fmap.functions.append(FunctionInfo(name=m.group(1), args=args))

    # Arrow functions assigned to const
    for m in re.finditer(r"(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s+)?\(([^)]*)\)\s*=>", content):
        args = [a.strip() for a in m.group(2).split(",") if a.strip()]
        fmap.functions.append(FunctionInfo(name=m.group(1), args=args))

    # Classes
    for m in re.finditer(r"class\s+(\w+)(?:\s+extends\s+(\w+))?", content):
        bases = [m.group(2)] if m.group(2) else []
        fmap.classes.append(ClassInfo(name=m.group(1), bases=bases))

    # Exports
    for m in re.finditer(r"module\.exports\s*=\s*(\{[^}]+\}|\w+)", content):
        fmap.exports.append(m.group(1)[:50])
    for m in re.finditer(r"export\s+(?:default\s+)?(?:class|function|const)\s+(\w+)", content):
        fmap.exports.append(m.group(1))

    return fmap
