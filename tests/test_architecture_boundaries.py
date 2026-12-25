"""架构依赖边界。"""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "fx"
FEATURES = SRC / "features"
_FORBIDDEN_DOMAIN = ("PySide6", "sqlmodel", "sqlalchemy", "fx.ui", "fx.presentation")


def _imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.append(node.module)
    return found


def _module_name(path: Path) -> str:
    parts = list(path.relative_to(SRC).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return "fx" if not parts else "fx." + ".".join(parts)


def _existing_modules() -> dict[str, Path]:
    found: dict[str, Path] = {}
    for path in SRC.rglob("*.py"):
        found[_module_name(path)] = path
    return found


def test_domain_modules_do_not_depend_on_qt_or_orm() -> None:
    offenders: list[str] = []
    domain_roots = [SRC / "domain", *FEATURES.glob("*/domain")]
    for root in domain_roots:
        if not root.exists():
            continue
        for path in root.rglob("*.py"):
            if "_sys.modules[__name__]" in path.read_text(encoding="utf-8"):
                continue
            for module in _imports(path):
                if module.startswith(_FORBIDDEN_DOMAIN):
                    offenders.append(f"{path.relative_to(SRC)} -> {module}")
    assert offenders == []


def test_features_do_not_import_other_feature_internals() -> None:
    offenders: list[str] = []
    for feature_dir in FEATURES.iterdir():
        if not feature_dir.is_dir():
            continue
        owner = feature_dir.name
        for path in feature_dir.rglob("*.py"):
            for module in _imports(path):
                if not module.startswith("fx.features."):
                    continue
                parts = module.split(".")
                if len(parts) < 3:
                    continue
                other = parts[2]
                if other == owner:
                    continue
                layer = parts[3] if len(parts) > 3 else ""
                if layer in {"infrastructure", "domain"}:
                    offenders.append(f"{path.relative_to(SRC)} -> {module}")
    assert offenders == []


def test_core_vfs_and_workspace_do_not_import_qt_adapters() -> None:
    offenders: list[str] = []
    for folder in (SRC / "core" / "vfs", SRC / "core" / "workspace", SRC / "core" / "tasks"):
        for path in folder.rglob("*.py"):
            for module in _imports(path):
                if module.startswith(("PySide6", "fx.ui", "fx.presentation")):
                    offenders.append(f"{path.relative_to(SRC)} -> {module}")
    assert offenders == []


def test_core_does_not_import_legacy_services() -> None:
    """Core 不得反向依赖旧 ``fx.services`` 工具箱。"""
    offenders: list[str] = []
    core = SRC / "core"
    for path in core.rglob("*.py"):
        for module in _imports(path):
            if module == "fx.services" or module.startswith("fx.services."):
                offenders.append(f"{path.relative_to(SRC)} -> {module}")
    assert offenders == []


def test_features_ui_and_presentation_do_not_import_legacy_services() -> None:
    """Feature、界面与 Presentation 不得再导入旧 ``fx.services``。"""
    offenders: list[str] = []
    roots = [SRC / "features", SRC / "ui", SRC / "presentation"]
    for root in roots:
        if not root.exists():
            continue
        for path in root.rglob("*.py"):
            for module in _imports(path):
                if module == "fx.services" or module.startswith("fx.services."):
                    offenders.append(f"{path.relative_to(SRC)} -> {module}")
    assert offenders == []
    assert not (SRC / "services").exists()


def test_core_does_not_import_features() -> None:
    offenders: list[str] = []
    core = SRC / "core"
    for path in core.rglob("*.py"):
        for module in _imports(path):
            if module == "fx.features" or module.startswith("fx.features."):
                offenders.append(f"{path.relative_to(SRC)} -> {module}")
    assert offenders == []


def test_application_does_not_import_ui() -> None:
    offenders: list[str] = []
    roots = [SRC / "core", *FEATURES.glob("*/application")]
    for root in roots:
        if not root.exists():
            continue
        for path in root.rglob("*.py"):
            for module in _imports(path):
                if module.startswith(("fx.ui", "fx.presentation", "PySide6")):
                    offenders.append(f"{path.relative_to(SRC)} -> {module}")
    assert offenders == []


def test_core_modules_have_no_import_cycles() -> None:
    modules = {
        name: path
        for name, path in _existing_modules().items()
        if name == "fx.core" or name.startswith("fx.core.")
    }
    graph: dict[str, set[str]] = {name: set() for name in modules}
    for name, path in modules.items():
        for imported in _imports(path):
            current = imported
            while current:
                if current in modules and current != name:
                    graph[name].add(current)
                    break
                if "." not in current:
                    break
                current = current.rsplit(".", 1)[0]

    visiting: set[str] = set()
    visited: set[str] = set()
    stack: list[str] = []
    cycles: list[str] = []

    def walk(node: str) -> None:
        visiting.add(node)
        stack.append(node)
        for nxt in sorted(graph[node]):
            if nxt in visiting:
                start = stack.index(nxt)
                cycles.append(" -> ".join([*stack[start:], nxt]))
            elif nxt not in visited:
                walk(nxt)
        stack.pop()
        visiting.remove(node)
        visited.add(node)

    for name in sorted(graph):
        if name not in visited:
            walk(name)
    assert cycles == []


def test_ui_and_presentation_do_not_import_feature_infrastructure() -> None:
    offenders: list[str] = []
    roots = [SRC / "ui", SRC / "presentation", *FEATURES.glob("*/presentation")]
    for root in roots:
        if not root.exists():
            continue
        for path in root.rglob("*.py"):
            for module in _imports(path):
                if module.startswith("fx.features.") and ".infrastructure" in module:
                    offenders.append(f"{path.relative_to(SRC)} -> {module}")
    assert offenders == []


def test_vfs_service_does_not_use_orm_rows() -> None:
    text = (SRC / "core" / "vfs" / "service.py").read_text(encoding="utf-8")
    assert "VfsNodeRow" not in text
    assert "fx.persistence.tables" not in text


def test_map_application_api_imports_domain_models() -> None:
    text = (FEATURES / "map" / "application" / "api.py").read_text(encoding="utf-8")
    assert "fx.features.map.domain.annotations" in text
    assert "fx.features.map.domain.document" in text
    assert "fx.features.map.domain.context" in text
    assert "fx.features.map.infrastructure.map_annotations.model" not in text
    assert "fx.features.map.infrastructure.ovital.model" not in text


def test_qsettings_is_only_constructed_in_adapter() -> None:
    allowed = SRC / "presentation" / "adapters" / "qt_settings.py"
    offenders: list[str] = []
    for path in SRC.rglob("*.py"):
        if path == allowed:
            continue
        text = path.read_text(encoding="utf-8")
        if "QSettings(" in text:
            offenders.append(str(path.relative_to(SRC)))
        for module in _imports(path):
            if module == "PySide6.QtCore":
                tree = ast.parse(text, filename=str(path))
                for node in ast.walk(tree):
                    if isinstance(node, ast.ImportFrom) and node.module == "PySide6.QtCore":
                        if any(alias.name == "QSettings" for alias in node.names):
                            offenders.append(f"{path.relative_to(SRC)} imports QSettings")
    assert offenders == []


_FEATURE_HOST_IMPLEMENTATIONS = (
    "fx.ui.host_shell",
    "fx.ui.worker_lifecycle",
    "fx.ui.user_preferences",
    "fx.ui.background_tasks",
    "fx.ui.task_worker",
    "fx.ui.signals",
    "fx.ui.components.status_bar",
    "fx.ui.generation_task_center",
    "fx.services",
)


def test_feature_presentation_does_not_import_host_implementations() -> None:
    """Feature Presentation 经 Host Port / Task Adapter / SettingsStore 使用宿主能力。"""
    offenders: list[str] = []
    for path in FEATURES.glob("*/presentation/**/*.py"):
        for module in _imports(path):
            if module == "fx.services" or module.startswith("fx.services."):
                offenders.append(f"{path.relative_to(SRC)} -> {module}")
                continue
            if module in _FEATURE_HOST_IMPLEMENTATIONS or any(
                module.startswith(prefix + ".") for prefix in _FEATURE_HOST_IMPLEMENTATIONS
            ):
                offenders.append(f"{path.relative_to(SRC)} -> {module}")
    assert offenders == []
    assert not (SRC / "services").exists()
    for leftover in (
        SRC / "ui" / "host_shell.py",
        SRC / "ui" / "task_worker.py",
        SRC / "ui" / "worker_lifecycle.py",
        SRC / "ui" / "background_tasks.py",
        SRC / "ui" / "tabs" / "ovital_map_preview_tab.py",
        SRC / "ui" / "tabs" / "ovital_map_export_tab.py",
    ):
        assert not leftover.exists(), leftover


def test_map_renderer_does_not_import_ui_widgets() -> None:
    renderer = FEATURES / "map" / "drawing" / "map_renderer.py"
    text = renderer.read_text(encoding="utf-8")
    assert "fx.ui.widgets" not in text
    fetcher = FEATURES / "map" / "infrastructure" / "map_export" / "tile_fetcher.py"
    assert "fx.ui.widgets" not in fetcher.read_text(encoding="utf-8")
