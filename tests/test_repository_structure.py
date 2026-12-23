"""Repository hygiene gates against zombie scripts and orphan modules."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = ROOT / "src" / "dataderby"
SCRIPTS_DIR = ROOT / "scripts"
TESTS_DIR = ROOT / "tests"
STRUCTURE_DOC = ROOT / "docs" / "design" / "project-structure.md"

ALLOWED_SCRIPTS = frozenset({"benchmark_phase0.py", "eval_v1.py"})
ALLOWED_ROOT_PYTHON = frozenset({"main.py"})
FORBIDDEN_MODULE_PREFIXES = ("mock_", "demo_")
FORBIDDEN_MODULE_NAMES = frozenset({"mock_phase1.py", "live_phase1_run.py"})


def _iter_python(paths: list[Path]) -> Iterator[Path]:
    for path in paths:
        if path.is_dir():
            yield from sorted(
                item for item in path.rglob("*.py") if "__pycache__" not in item.parts
            )
        elif path.suffix == ".py":
            yield path


def _all_code_paths() -> list[Path]:
    return [
        ROOT / "src",
        ROOT / "tests",
        SCRIPTS_DIR,
        ROOT / "main.py",
    ]


def _imported_dataderby_modules() -> set[str]:
    imported: set[str] = set()
    for path in _iter_python(_all_code_paths()):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    parts = alias.name.split(".")
                    if len(parts) > 1 and parts[0] == "dataderby":
                        imported.add(parts[1])
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                parts = module.split(".")
                if parts[0] == "dataderby":
                    if len(parts) > 1:
                        imported.add(parts[1])
                    else:
                        imported.update(alias.name for alias in node.names)
    return imported


def test_scripts_are_allowlisted_documented_runnable_entrypoints() -> None:
    """scripts/ is a small, explicit operator surface, not a junk drawer."""
    actual_scripts = {
        path.name for path in SCRIPTS_DIR.iterdir() if path.is_file() and path.suffix == ".py"
    }
    assert actual_scripts == ALLOWED_SCRIPTS

    for entry in SCRIPTS_DIR.iterdir():
        if entry.name == "__pycache__":
            continue
        assert entry.is_file(), f"unexpected directory in scripts/: {entry.name}"
        assert entry.name in ALLOWED_SCRIPTS or entry.name == "README.md", (
            f"undeclared file in scripts/: {entry.name}"
        )

    readme = (SCRIPTS_DIR / "README.md").read_text(encoding="utf-8")
    for name in sorted(ALLOWED_SCRIPTS):
        assert name in readme, f"{name} must be documented in scripts/README.md"
        tree = ast.parse((SCRIPTS_DIR / name).read_text(encoding="utf-8"))
        top_level_functions = {
            node.name
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        assert "main" in top_level_functions, f"{name} must expose main()"
        has_main_guard = any(
            isinstance(node, ast.If)
            and "__name__" in ast.unparse(node.test)
            and "__main__" in ast.unparse(node.test)
            for node in tree.body
        )
        assert has_main_guard, f"{name} must be runnable as a script"


def test_production_and_tests_do_not_import_or_dynamically_load_scripts() -> None:
    """Reusable logic belongs in src/dataderby; scripts are not library code."""
    for path in _iter_python([ROOT / "src", TESTS_DIR]):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] != "scripts", (
                        f"{path.relative_to(ROOT)} imports scripts as a library"
                    )
            elif isinstance(node, ast.ImportFrom):
                assert (node.module or "").split(".")[0] != "scripts", (
                    f"{path.relative_to(ROOT)} imports from scripts"
                )
            elif isinstance(node, ast.Call):
                called = ast.unparse(node.func)
                assert "spec_from_file_location" not in called, (
                    f"{path.relative_to(ROOT)} dynamically loads a file instead of importing"
                )


def test_source_modules_are_used_and_documented() -> None:
    """No orphan production modules; the structure map stays current."""
    module_files = sorted(
        path for path in SRC_ROOT.glob("*.py") if path.name not in {"__init__.py", "__main__.py"}
    )
    module_names = {path.stem for path in module_files}
    imported = _imported_dataderby_modules()
    orphans = sorted(module_names - imported)
    assert not orphans, f"orphan source modules not imported anywhere: {orphans}"

    structure_doc = STRUCTURE_DOC.read_text(encoding="utf-8")
    undocumented = sorted(
        module_name for module_name in module_names if f"{module_name}.py" not in structure_doc
    )
    assert not undocumented, (
        f"source modules missing from docs/design/project-structure.md: {undocumented}"
    )


def test_no_demo_or_mock_modules_or_stray_root_python() -> None:
    """Prevent demo/mock scripts and ad-hoc root scripts from returning."""
    root_python = {path.name for path in ROOT.iterdir() if path.is_file() and path.suffix == ".py"}
    assert root_python == ALLOWED_ROOT_PYTHON

    for folder in (SRC_ROOT, SCRIPTS_DIR, TESTS_DIR):
        for path in _iter_python([folder]):
            assert path.name not in FORBIDDEN_MODULE_NAMES, f"zombie script returned: {path}"
            assert not path.name.startswith(FORBIDDEN_MODULE_PREFIXES), (
                f"demo/mock module not allowed outside tests fixtures: {path}"
            )


def test_local_documentation_links_resolve() -> None:
    """Docs must not link to deleted files or stale paths."""
    missing: list[str] = []
    for path in sorted((ROOT / "docs").rglob("*.md")):
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r"\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)", text):
            target = match.group(1)
            if target.startswith("#") or "://" in target or target.startswith(("mailto:", "file:")):
                continue
            relative = unquote(target.split("#", 1)[0])
            if relative and not (path.parent / relative).exists():
                missing.append(f"{path.relative_to(ROOT)} -> {target}")

    class _HtmlRefs(HTMLParser):
        def __init__(self) -> None:
            super().__init__()
            self.refs: list[str] = []

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            for key, value in attrs:
                if key in {"href", "src"} and value:
                    self.refs.append(value)

    for path in sorted((ROOT / "docs").rglob("*.html")):
        parser = _HtmlRefs()
        parser.feed(path.read_text(encoding="utf-8"))
        for ref in parser.refs:
            if ref.startswith(("#", "http:", "https:", "mailto:", "data:", "javascript:", "file:")):
                continue
            relative = unquote(ref.split("#", 1)[0])
            if relative and not (path.parent / relative).exists():
                missing.append(f"{path.relative_to(ROOT)} -> {ref}")

    assert not missing, "broken local documentation links:\n" + "\n".join(missing)
