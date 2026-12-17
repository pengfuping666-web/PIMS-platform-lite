"""Architecture red lines, asserted independently of the rest of the suite.

These checks are static (AST) where possible and runtime where the property is
about laziness or resource ownership.
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

FORBIDDEN_ALGORITHM = {
    "os",
    "pathlib",
    "shutil",
    "sqlite3",
    "cantera",
    "nicegui",
    "typer",
    "requests",
    "app",
}


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
    return found


def _is_prefix(module: str, prefix: str) -> bool:
    return module == prefix or module.startswith(prefix + ".")


def test_algorithms_are_pure():
    for path in (ROOT / "app" / "algorithms").glob("*.py"):
        bad = set()
        for module in _imports(path):
            top = module.split(".")[0]
            if top in FORBIDDEN_ALGORITHM or module == "app" or module.startswith("app."):
                bad.add(module)
        assert not bad, f"{path.name} imports forbidden modules {sorted(bad)}"


def test_data_layer_does_not_depend_upwards():
    forbidden = ("app.schemas", "app.tools", "app.services", "app.interface", "app.runner", "cantera")
    for path in (ROOT / "app" / "data").glob("*.py"):
        imports = _imports(path)
        bad = {m for m in imports if any(_is_prefix(m, p) for p in forbidden)}
        assert not bad, f"{path.relative_to(ROOT)} imports {sorted(bad)}"


def test_runner_does_not_import_tools():
    imports = _imports(ROOT / "app" / "runner.py")
    bad = {m for m in imports if _is_prefix(m, "app.tools")}
    assert not bad, f"runner imports {sorted(bad)}"


def test_interface_boundaries_and_no_plotly():
    forbidden = ("app.tools", "app.algorithms", "app.data", "app.runner", "plotly")
    for path in (ROOT / "app" / "interface").rglob("*.py"):
        imports = _imports(path)
        bad = {m for m in imports if any(_is_prefix(m, p) for p in forbidden)}
        assert not bad, f"{path.relative_to(ROOT)} imports {sorted(bad)}"


def test_interface_only_talks_to_service_methods():
    """No direct store/storage/db/runner access through the container."""

    forbidden_attrs = {"store", "storage", "db", "runner"}
    container_names = {"svc", "services", "container", "service_container"}
    for path in (ROOT / "app" / "interface").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Attribute) or node.attr not in forbidden_attrs:
                continue
            value = node.value
            if isinstance(value, ast.Name) and value.id in container_names:
                raise AssertionError(f"{path.relative_to(ROOT)}:{node.lineno} accesses {value.id}.{node.attr}")


def test_app_never_imports_scripts():
    for path in (ROOT / "app").rglob("*.py"):
        imports = _imports(path)
        bad = {m for m in imports if _is_prefix(m, "scripts")}
        assert not bad, f"{path.relative_to(ROOT)} imports {sorted(bad)}"


def test_gui_services_are_lazy():
    tree = ast.parse((ROOT / "app" / "interface" / "gui" / "main.py").read_text(encoding="utf-8"))
    for node in tree.body:
        for child in ast.walk(node):
            if isinstance(child, ast.Call):
                func = child.func
                if isinstance(func, ast.Attribute) and func.attr == "build":
                    raise AssertionError("gui/main.py builds ServiceContainer at import time")
    imports = _imports(ROOT / "app" / "interface" / "gui" / "main.py")
    assert "app.services" not in imports, "gui/main.py must use the lazy get_services() helper"

    init_tree = ast.parse(
        (ROOT / "app" / "interface" / "gui" / "__init__.py").read_text(encoding="utf-8")
    )
    builds = [
        child
        for node in init_tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "get_services"
        for child in ast.walk(node)
        if isinstance(child, ast.Call)
        and isinstance(child.func, ast.Attribute)
        and child.func.attr == "build"
    ]
    assert builds, "lazy builder missing from gui/__init__.py"


def test_container_is_a_context_manager():
    from app.config import AppSettings
    from app.data.mech_store import MechStore
    from app.data.storage import RunStorage
    from app.runner import LocalRunner
    from app.services import ServiceContainer

    assert hasattr(ServiceContainer, "__enter__") and hasattr(ServiceContainer, "__exit__")
    tree = ast.parse((ROOT / "app" / "services" / "__init__.py").read_text(encoding="utf-8"))
    methods = {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
    }
    assert {"__enter__", "__exit__", "close"} <= methods

    # The runner must not create its executor in __init__.
    runner_tree = ast.parse((ROOT / "app" / "runner.py").read_text(encoding="utf-8"))
    init_node = next(
        node
        for node in ast.walk(runner_tree)
        if isinstance(node, ast.FunctionDef) and node.name == "__init__"
    )
    calls = {
        child.func.id
        for child in ast.walk(init_node)
        if isinstance(child, ast.Call) and isinstance(child.func, ast.Name)
    }
    assert "ProcessPoolExecutor" not in calls


def test_pure_query_cli_never_creates_a_process_pool(tmp_path: Path):
    code = """
import concurrent.futures as cf

class _Boom:
    def __init__(self, *args, **kwargs):
        raise SystemExit("ProcessPoolExecutor was created by a pure query")

cf.ProcessPoolExecutor = _Boom

from typer.testing import CliRunner
from app.interface.cli import app

result = CliRunner().invoke(app, ["pics", "manifest", "--json"])
assert result.exit_code == 0, result.output
print("ok")
"""
    completed = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert completed.returncode == 0, completed.stderr[-4000:]
    assert "ok" in completed.stdout

def test_external_workspace_requires_explicit_opt_in(monkeypatch, tmp_path: Path):
    from app.config import PROJECT_ROOT, AppSettings

    external = tmp_path / "external_workspace"
    monkeypatch.setenv("WORKSPACE_DIR", str(external))
    monkeypatch.delenv("PICS_ALLOW_EXTERNAL_WORKSPACE", raising=False)
    guarded = AppSettings.from_env()
    assert guarded.workspace_dir == (PROJECT_ROOT / "workspace").resolve()

    monkeypatch.setenv("PICS_ALLOW_EXTERNAL_WORKSPACE", "1")
    allowed = AppSettings.from_env()
    assert allowed.workspace_dir == external.resolve()


def test_poll_records_broken_process_pool_as_failed(tmp_path: Path):
    from concurrent.futures.process import BrokenProcessPool

    from app.config import AppSettings
    from app.data.storage import RunStorage
    from app.runner import LocalRunner
    from app.schemas import JobRecord

    settings = AppSettings(
        mech_hub_dir=ROOT / "mech_hub",
        pics_db_path=ROOT / "local_db" / "pics.sqlite",
        workspace_dir=tmp_path / "workspace",
        species_anchor_path=ROOT / "scripts" / "species_canonical_anchor.json",
        app_host="127.0.0.1",
        app_port=0,
        max_workers=1,
    )
    storage = RunStorage(settings.workspace_dir)
    run_id = storage.create_run("crash_run")
    runner = LocalRunner(settings, storage)
    record = JobRecord(job_id="job_crash", run_id=run_id, status="running")
    runner._jobs[record.job_id] = record
    storage.write_job(run_id, record.job_id, record.model_dump(mode="json"))

    class _BrokenFuture:
        def done(self) -> bool:
            return True

        def result(self):
            raise BrokenProcessPool("simulated child crash")

    runner._futures[record.job_id] = _BrokenFuture()
    outcome = runner.poll(record.job_id)
    assert outcome.status == "failed"
    assert "BrokenProcessPool" in (outcome.error or "")
    persisted = storage.read_job(run_id, record.job_id)
    assert persisted["status"] == "failed"
