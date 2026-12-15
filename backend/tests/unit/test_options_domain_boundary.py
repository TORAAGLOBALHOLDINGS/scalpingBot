"""Options domain must stay strictly separated from the scalping trading stack."""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "scalper"

# Scalping trading stack: options may not import these, and they may not import options.
SCALPING_PACKAGES = (
    "strategies",
    "risk",
    "execution",
    "paper",
    "engine",
    "backtest",
    "exchanges",
    "instruments",
    "ml",
    "studio",
    "marketdata",
    "indicators",
    "accounting",
    "worker",
)


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(), filename=str(path))
    mods: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            mods.add(node.module)
    return mods


def test_options_does_not_import_scalping_stack() -> None:
    violations: list[str] = []
    for py in (SRC / "options").rglob("*.py"):
        for mod in _imports(py):
            for pkg in SCALPING_PACKAGES:
                if mod == f"scalper.{pkg}" or mod.startswith(f"scalper.{pkg}."):
                    violations.append(f"{py.relative_to(SRC)} imports {mod}")
            # Shared ORM models: only identity (users/audit) may be referenced.
            if mod.startswith("scalper.db.models") and mod != "scalper.db.models.identity":
                violations.append(f"{py.relative_to(SRC)} imports scalping ORM module {mod}")
            if mod.startswith("scalper.domain"):
                violations.append(f"{py.relative_to(SRC)} imports scalping enums {mod}")
    assert not violations, "\n".join(violations)


def test_scalping_stack_does_not_import_options() -> None:
    violations: list[str] = []
    for pkg in SCALPING_PACKAGES:
        for py in (SRC / pkg).rglob("*.py"):
            for mod in _imports(py):
                if mod == "scalper.options" or mod.startswith("scalper.options."):
                    violations.append(f"{py.relative_to(SRC)} imports {mod}")
    assert not violations, "\n".join(violations)


def test_options_tables_are_namespaced_and_disjoint_from_scalping() -> None:
    import scalper.db.models as scalping_models
    import scalper.options.persistence.models as options_models

    scalping_tables = {
        getattr(getattr(scalping_models, n), "__tablename__", None) for n in scalping_models.__all__
    } - {None}
    option_tables = {
        obj.__tablename__
        for obj in vars(options_models).values()
        if isinstance(obj, type)
        and hasattr(obj, "__tablename__")
        and obj.__module__ == options_models.__name__
    }
    assert option_tables, "no options tables registered"
    assert all(t.startswith("options_") for t in option_tables)
    assert option_tables.isdisjoint(scalping_tables)


def test_options_live_flag_is_independent_from_scalping_flag() -> None:
    from scalper.core.config import Settings

    fields = Settings.model_fields
    assert "options_live_trading_enabled" in fields
    assert fields["options_live_trading_enabled"].default is False
    assert fields["live_trading_enabled"].default is False
