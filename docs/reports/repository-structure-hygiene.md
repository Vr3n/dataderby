# Repository structure hygiene: allowlisted scripts, no orphan modules, live doc links

**Status:** implemented on `feat/v1-live-adapter`; awaiting review
**Date:** 2026-12-23
**Base:** `feat/v1-live-adapter` (`live adapter` commit)
**Design:** [`docs/design/project-structure.md`](../design/project-structure.md)

## Goal

Make repository structure a checked contract rather than a convention people
forget. The project should keep reusable code in `src/dataderby/`, reserve
`scripts/` for a short allowlisted operator surface, and fail CI when a zombie
script, orphan module, broken local doc link or unapproved root Python file
appears.

## Research baseline

The rules were compared with public project layouts and similar codebases:

| Source | Practice borrowed |
|---|---|
| [PyPA src layout](https://packaging.python.org/en/latest/discussions/src-layout-vs-flat-layout/) and [Python Packaging guide](https://packaging.python.org/tutorials/packaging-projects/) | Package code under `src/dataderby/`; tests outside the package; console entry points declared in `pyproject.toml` |
| [Python Packaging CLI guide](https://packaging.python.org/en/latest/guides/creating-command-line-tools) | One package CLI with `cli.py` + `__main__.py`; helper logic is importable modules |
| [Cookiecutter Data Science](https://cookiecutter-data-science.drivendata.org/) | Raw data immutable and git-ignored; data, code, docs and reports separated; `pyproject.toml` owns tooling |
| [dbt project structure](https://docs.getdbt.com/best-practices/how-we-structure/1-guide-overview) | Source-facing staging separated from reusable logic and marts; tests close to the contract they protect |
| [Dagster project organization](https://dagster.io/docs/guides/build/projects/project-structure/organizing-dagster-projects) | Pure transforms separated from I/O resources; tests directly target pure functions |
| [soccerdata](https://github.com/probberechts/soccerdata) | One module per source concern; cached/offline test data instead of live scraping in tests; docs and CI in-repo |
| [whoscored-opta-events-scraper](https://github.com/moosterwegel/whoscored-opta-events-scraper) | Scraper, parser modules and explicit data/cache directories separated |

**Local adaptation:** V1 stays small. SQL DDL remains two reviewed files in
`sql/` rather than splitting into dbt-style staging/intermediate/marts folders
before there is enough SQL to justify it. No notebook or ML directories are
added because the project owns neither notebooks nor models. Raw football HTML
is not committed; tests use synthetic/offline fixtures or temp directories.

## What changed

| File | Change | Why |
|---|---|---|
| `docs/design/project-structure.md` | Added research comparison, repository hygiene rules, file-placement table, removal protocol and enforcement test table | One source of truth for where code goes and why |
| `tests/test_repository_structure.py` | Added 5 structural gates: scripts allowlist, no script imports/dynamic loading, no orphan modules + doc map coverage, no demo/mock modules or stray root Python, local doc links resolve | Turns structure rules into CI failures |
| `scripts/README.md` | Documents only active scripts and the script admission/removal process | New scripts require deliberate allowlist and README updates |
| `README.md` | Layout and quality gates now point at allowlisted scripts and the structure tests | New contributors see the policy before adding files |
| Historical reports (`v1-live-4match-run.md`, `v1-live-fixes-viability.md`, `v1-mock-run.md`) | Relative links to removed demo scripts point at immutable commit `c4c175d` | No broken local doc links; historical evidence stays reachable |

## Rules enforced

1. **Production logic only in `src/dataderby/`.** Root Python is exactly
   `main.py`; it and `src/dataderby/__main__.py` are thin CLI shims.
2. **`scripts/` exact allowlist:** `benchmark_phase0.py`, `eval_v1.py`.
   Every script must be listed in `scripts/README.md`, define `main()` and
   carry an `if __name__ == "__main__"` guard.
3. **No script coupling:** `src/` and `tests/` may not import `scripts` or
   dynamically load script files with `spec_from_file_location`.
4. **No orphan modules:** every `src/dataderby/*.py` module is imported
   somewhere and appears in `docs/design/project-structure.md`.
5. **No zombie names:** `mock_*`, `demo_*`, `mock_phase1.py`,
   `live_phase1_run.py` are forbidden in `src/` and `scripts/`.
6. **No polluted docs:** local Markdown/HTML links under `docs/` must resolve.

### Adding a script or module

- Reusable logic → new module in `src/dataderby/`, imported by production or
  tests, documented in `project-structure.md`.
- Operator command → add a CLI subcommand in `src/dataderby/cli.py`.
- Truly operator-only lever → update `scripts/README.md` **and**
  `ALLOWED_SCRIPTS` in `tests/test_repository_structure.py`; expose `main()`
  and the entry guard.
- Delete old script/code in the same commit; migrate any still-needed logic to
  `src/`, update tests and local doc links (or point historical reports at the
  immutable commit URL).

## Test matrix

| Gate test | What it pins | What it deliberately does not pin |
|---|---|---|
| `test_scripts_are_allowlisted_documented_runnable_entrypoints` | Exact script allowlist, README entry, `main()` and entry guard | Whether a new operator lever is useful; humans decide before adding it |
| `test_production_and_tests_do_not_import_or_dynamically_load_scripts` | No `scripts` imports or `spec_from_file_location` in `src/` or `tests/` | Runtime behavior of scripts themselves |
| `test_source_modules_are_used_and_documented` | Every source module is imported somewhere and listed in the structure map | Dead code inside an imported module |
| `test_no_demo_or_mock_modules_or_stray_root_python` | No demo/mock modules; only `main.py` at root | Test fixture names inside `tests/` |
| `test_local_documentation_links_resolve` | Local Markdown/HTML links under `docs/` exist | External URL availability |

## Evidence

```text
$ uv run ruff format --check
60 files already formatted

$ uv run ruff check
All checks passed!

$ uv run mypy
Success: no issues found in 30 source files

$ uv run pytest -q
140 passed

$ uv run python -X utf8 scripts/eval_v1.py --out C:/Users/Viren/AppData/Local/Temp/opencode/v1_eval
... 15/15 checks passed ...
all_passed=True
```

Removed zombie scripts in commit `e576b06`: `scripts/mock_phase1.py` and
`scripts/live_phase1_run.py` (5,802 lines deleted); their feed parsers are now
in `src/dataderby/whoscored_feeds.py` and tests exercise production stores.

## Open items

- Python-level is guarded; a pre-commit hook is not installed yet. CI runs
  `pytest`, which carries the structure gates.
- No import-linter/pyproject dependency-boundary rule yet; current gate checks
  script coupling and orphans, not every internal module direction.
- Docs link checker covers local Markdown/HTML links only; external links are
  not fetched in CI.

## Risks and mitigations

| Risk | Mitigation |
|---|---|
| A developer adds a helper script for convenience | Exact allowlist fails in CI; policy says use `src/` or CLI subcommand |
| Tests keep dead demo code alive | No `scripts` imports or dynamic loading in `tests/` |
| New module silently rots | Orphan-module gate + structure map requirement |
| Deleted file breaks historical docs | Link gate + immutable commit URL guidance |
| Structure doc drifts | Source module and script documentation assertions |

## References

- [Project structure design](../design/project-structure.md)
- [Scripts README](../../scripts/README.md)
- [Live adapter report](v1-live-adapter.md)
- [Tests: repository structure](../../tests/test_repository_structure.py)
- External sources linked in the research baseline table above.
