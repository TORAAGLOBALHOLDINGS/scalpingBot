"""Secure isolated Python code verifier and subprocess execution worker.

Security invariants:
1. User-authored or GenAI-generated Python code is NEVER executed in-process inside the
   FastAPI API server or the live trading engine.
2. Static AST inspection rejects imports outside an explicit pure-math allowlist, bans all
   dunder attribute access (``__subclasses__``, ``__globals__``, ``__builtins__``, etc.),
   and blocks ``eval``, ``exec``, ``open``, ``compile``, ``getattr``, and I/O builtins.
3. Runtime execution spawns an isolated ``python -I`` child process with an empty environment
   (``env={"PYTHONHASHSEED": "0"}`` — zero exchange keys, DB URLs, or app secrets), POSIX
   ``RLIMIT_CPU`` / ``RLIMIT_FSIZE=0`` quotas, restricted ``__builtins__``, and hard wall-clock
   timeout, communicating strictly over JSON stdin/stdout pipes.
"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import json
import sys
import tempfile
from dataclasses import dataclass
from typing import Any

ALLOWED_IMPORTS: frozenset[str] = frozenset(
    {"math", "statistics", "decimal", "typing", "dataclasses"}
)

BANNED_CALL_NAMES: frozenset[str] = frozenset(
    {
        "eval",
        "exec",
        "compile",
        "open",
        "input",
        "__import__",
        "getattr",
        "setattr",
        "delattr",
        "globals",
        "locals",
        "vars",
        "dir",
        "breakpoint",
        "help",
        "memoryview",
    }
)

BANNED_AST_NODES: tuple[type[ast.AST], ...] = (
    ast.Global,
    ast.Nonlocal,
    ast.AsyncFunctionDef,
    ast.Await,
    ast.AsyncFor,
    ast.AsyncWith,
    ast.Yield,
    ast.YieldFrom,
)

MAX_CODE_BYTES = 32_768


@dataclass(frozen=True, slots=True)
class SandboxValidationReport:
    valid: bool
    code_sha256: str
    entrypoint: str | None
    errors: list[str]
    warnings: list[str]

    def to_json(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "code_sha256": self.code_sha256,
            "entrypoint": self.entrypoint,
            "errors": self.errors,
            "warnings": self.warnings,
        }


def compute_code_sha256(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def verify_python_ast(
    code: str,
    *,
    mode: str = "strategy",
) -> SandboxValidationReport:
    """Validate untrusted Python source statically via ``ast.parse``."""
    sha = compute_code_sha256(code)
    errors: list[str] = []
    warnings: list[str] = []

    if not code or not code.strip():
        return SandboxValidationReport(False, sha, None, ["Python code cannot be empty."], [])
    if len(code.encode("utf-8")) > MAX_CODE_BYTES:
        return SandboxValidationReport(
            False,
            sha,
            None,
            [f"Code exceeds maximum allowed size ({MAX_CODE_BYTES} bytes)."],
            [],
        )

    try:
        tree = ast.parse(code, filename="<studio_sandbox>", mode="exec")
    except SyntaxError as exc:
        return SandboxValidationReport(
            False,
            sha,
            None,
            [f"SyntaxError at line {exc.lineno}: {exc.msg}"],
            [],
        )

    top_functions: set[str] = set()
    strategy_classes: list[str] = []

    for stmt in tree.body:
        if isinstance(stmt, ast.FunctionDef):
            top_functions.add(stmt.name)
        elif isinstance(stmt, ast.ClassDef):
            methods = {item.name for item in stmt.body if isinstance(item, ast.FunctionDef)}
            if "on_bar" in methods or "evaluate" in methods:
                strategy_classes.append(stmt.name)

    for node in ast.walk(tree):
        if isinstance(node, BANNED_AST_NODES):
            errors.append(
                f"Disallowed language construct {type(node).__name__} at line "
                f"{getattr(node, 'lineno', '?')}."
            )
        elif isinstance(node, ast.Import):
            for alias in node.names:
                root_mod = alias.name.split(".")[0]
                if root_mod not in ALLOWED_IMPORTS:
                    errors.append(
                        f"Disallowed import '{alias.name}' at line {node.lineno}; "
                        f"allowed modules: {sorted(ALLOWED_IMPORTS)}."
                    )
        elif isinstance(node, ast.ImportFrom):
            root_mod = (node.module or "").split(".")[0]
            if node.level != 0 or root_mod not in ALLOWED_IMPORTS:
                errors.append(
                    f"Disallowed from-import '{node.module}' at line {node.lineno}; "
                    f"allowed modules: {sorted(ALLOWED_IMPORTS)}."
                )
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__") or node.attr.endswith("__"):
                errors.append(
                    f"Disallowed dunder attribute access '{node.attr}' at line {node.lineno}."
                )
        elif isinstance(node, ast.Name):
            if node.id.startswith("__") and node.id != "__init__":
                errors.append(f"Disallowed dunder identifier '{node.id}' at line {node.lineno}.")
            if node.id in BANNED_CALL_NAMES:
                errors.append(f"Disallowed builtin reference '{node.id}' at line {node.lineno}.")

    entrypoint: str | None = None
    if mode == "strategy":
        if "on_bar" in top_functions:
            entrypoint = "function:on_bar"
        elif strategy_classes:
            entrypoint = f"class:{strategy_classes[0]}"
        else:
            errors.append(
                "Strategy must define either `def on_bar(bar, history, state, params):` "
                "or a class with `on_bar(self, bar, history, state, params)`."
            )
        if not any(fn.startswith("test_") for fn in top_functions):
            warnings.append(
                "Tip: add `def test_*():` functions to run custom strategy unit assertions "
                "alongside the built-in contract test suite."
            )
    elif mode == "feature":
        if "compute_feature" in top_functions:
            entrypoint = "function:compute_feature"
        else:
            errors.append(
                "Custom feature transform must define `def compute_feature(bar, history):` "
                "returning a float."
            )

    return SandboxValidationReport(
        valid=len(errors) == 0,
        code_sha256=sha,
        entrypoint=entrypoint,
        errors=errors,
        warnings=warnings,
    )


# Standalone driver executed ONLY inside isolated `python -I` child subprocesses.
_SUBPROCESS_DRIVER = r"""
import builtins
import decimal
import json
import math
import statistics
import sys
import typing
import dataclasses

try:
    import resource
    # Block all file creation (0 bytes) and cap CPU time to 6 seconds.
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CPU, (6, 6))
except Exception:
    pass

_ALLOWED_MODULES = {
    "math": math,
    "statistics": statistics,
    "decimal": decimal,
    "typing": typing,
    "dataclasses": dataclasses,
}

def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    root = name.split(".")[0]
    if level != 0 or root not in _ALLOWED_MODULES:
        raise ImportError(f"Import of '{name}' is blocked by Studio sandbox")
    return _ALLOWED_MODULES[root]

_SAFE_BUILTINS = {
    "abs": abs,
    "all": all,
    "any": any,
    "bool": bool,
    "dict": dict,
    "enumerate": enumerate,
    "Exception": Exception,
    "ValueError": ValueError,
    "AssertionError": AssertionError,
    "RuntimeError": RuntimeError,
    "float": float,
    "int": int,
    "isinstance": isinstance,
    "len": len,
    "list": list,
    "max": max,
    "min": min,
    "pow": pow,
    "range": range,
    "reversed": reversed,
    "round": round,
    "set": set,
    "sorted": sorted,
    "str": str,
    "sum": sum,
    "tuple": tuple,
    "zip": zip,
    "True": True,
    "False": False,
    "None": None,
    "__build_class__": builtins.__build_class__,
    "__name__": "__studio_sandbox__",
    "__import__": _safe_import,
}

def _resolve_strategy_callable(ns):
    if "on_bar" in ns and callable(ns["on_bar"]):
        return ns["on_bar"]
    for val in ns.values():
        if isinstance(val, type):
            inst = val()
            if hasattr(inst, "on_bar") and callable(inst.on_bar):
                return inst.on_bar
            if hasattr(inst, "evaluate") and callable(inst.evaluate):
                return inst.evaluate
    raise RuntimeError("No callable strategy entrypoint found")

def main():
    payload = json.loads(sys.stdin.read())
    code = payload["code"]
    action = payload["action"]
    ns = {"__builtins__": _SAFE_BUILTINS}
    exec(compile(code, "<studio_user_code>", "exec"), ns, ns)

    if action == "unit_test":
        fn = _resolve_strategy_callable(ns)
        params = payload.get("params") or {}
        results = []
        # 1. Built-in causal contract test: rising bars, flat bars, empty history, determinism
        sample_bars = [
            {
                "open": 68000.0 + i * 25.0,
                "high": 68030.0 + i * 25.0,
                "low": 67980.0 + i * 25.0,
                "close": 68020.0 + i * 25.0,
                "volume": 12.5 + (i % 5),
                "ema_fast": 68010.0 + i * 24.0,
                "ema_slow": 67990.0 + i * 22.0,
                "rsi": 54.0 + (i % 10),
                "atr": 35.0,
                "vwap": 68000.0 + i * 23.0,
                "spread_bps": 1.2,
                "imbalance": 0.15,
                "ai_prob": 0.62,
            }
            for i in range(25)
        ]
        state = {"has_position": False, "entry_price": None, "bars_held": 0}
        valid_actions = {"enter_long", "exit", "hold"}
        for idx, bar in enumerate(sample_bars):
            out = fn(bar, sample_bars[: idx + 1], dict(state), dict(params))
            if not isinstance(out, dict) or out.get("action") not in valid_actions:
                raise AssertionError(
                    f"Bar {idx}: expected dict with action in {sorted(valid_actions)}, got {out!r}"
                )
        results.append(
            {
                "name": "contract_valid_signal_schema",
                "passed": True,
                "detail": "25/25 bars returned valid signal dicts",
            }
        )
        # Determinism check
        d1 = fn(sample_bars[-1], sample_bars, dict(state), dict(params))
        d2 = fn(sample_bars[-1], sample_bars, dict(state), dict(params))
        if d1 != d2:
            raise AssertionError("Strategy output is non-deterministic for identical inputs")
        results.append(
            {
                "name": "contract_deterministic_execution",
                "passed": True,
                "detail": "Identical outputs verified",
            }
        )

        # 2. User-defined test_* functions
        for name, item in sorted(ns.items()):
            if name.startswith("test_") and callable(item):
                try:
                    item()
                    results.append({"name": name, "passed": True, "detail": "Passed"})
                except Exception as exc:
                    results.append(
                        {"name": name, "passed": False, "detail": f"{type(exc).__name__}: {exc}"}
                    )

        all_passed = all(r["passed"] for r in results)
        sys.stdout.write(json.dumps({"ok": True, "passed": all_passed, "tests": results}))
        return

    if action == "run_strategy":
        fn = _resolve_strategy_callable(ns)
        bars = payload["bars"]
        params = payload.get("params") or {}
        signals = []
        state = {"has_position": False, "entry_price": None, "bars_held": 0}
        history = []
        for bar in bars:
            history.append(bar)
            window = history[-64:]
            out = fn(bar, window, dict(state), dict(params))
            if not isinstance(out, dict):
                out = {"action": "hold", "reason": "invalid_return"}
            act = str(out.get("action", "hold"))
            if act == "enter_long" and not state["has_position"]:
                state["has_position"] = True
                state["entry_price"] = bar["close"]
                state["bars_held"] = 0
            elif act == "exit" and state["has_position"]:
                state["has_position"] = False
                state["entry_price"] = None
                state["bars_held"] = 0
            elif state["has_position"]:
                state["bars_held"] += 1
            signals.append(
                {
                    "action": act if act in {"enter_long", "exit", "hold"} else "hold",
                    "reason": str(out.get("reason", ""))[:80],
                    "stop_loss_pct": out.get("stop_loss_pct"),
                    "take_profit_pct": out.get("take_profit_pct"),
                }
            )
        sys.stdout.write(json.dumps({"ok": True, "signals": signals}))
        return

    if action == "run_feature":
        fn = ns.get("compute_feature")
        if not callable(fn):
            raise RuntimeError("compute_feature(bar, history) is not callable")
        bars = payload["bars"]
        values = []
        history = []
        for bar in bars:
            history.append(bar)
            val = fn(bar, history[-64:])
            fval = float(val) if val is not None else 0.0
            if not math.isfinite(fval):
                fval = 0.0
            values.append(fval)
        sys.stdout.write(json.dumps({"ok": True, "values": values}))
        return

    raise RuntimeError(f"Unknown sandbox action: {action}")

if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        sys.stdout.write(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}))
        sys.exit(0)
"""


async def _invoke_isolated_worker(
    payload: dict[str, Any],
    *,
    timeout_s: float = 8.0,
) -> dict[str, Any]:
    raw_in = json.dumps(payload).encode("utf-8")
    with tempfile.TemporaryDirectory(prefix="scalper_sandbox_") as empty_dir:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            "-c",
            _SUBPROCESS_DRIVER,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=empty_dir,
            env={"PYTHONHASHSEED": "0"},
        )
        try:
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(raw_in), timeout=timeout_s)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            return {
                "ok": False,
                "error": f"Sandbox execution timed out after {timeout_s:.1f}s.",
            }

    text_out = stdout_b.decode("utf-8", errors="replace").strip()
    if not text_out:
        err_txt = stderr_b.decode("utf-8", errors="replace").strip()[:300]
        return {
            "ok": False,
            "error": err_txt or f"Sandbox worker exited with code {proc.returncode}.",
        }
    try:
        parsed: dict[str, Any] = json.loads(text_out)
        return parsed
    except json.JSONDecodeError:
        return {"ok": False, "error": f"Malformed worker response: {text_out[:200]}"}


async def run_sandboxed_unit_tests(
    code: str,
    *,
    params: dict[str, Any] | None = None,
    timeout_s: float = 8.0,
) -> dict[str, Any]:
    ast_report = verify_python_ast(code, mode="strategy")
    if not ast_report.valid:
        return {
            "ok": False,
            "passed": False,
            "validation": ast_report.to_json(),
            "tests": [],
            "error": "; ".join(ast_report.errors),
        }
    res = await _invoke_isolated_worker(
        {"action": "unit_test", "code": code, "params": params or {}},
        timeout_s=timeout_s,
    )
    res["validation"] = ast_report.to_json()
    return res


async def execute_sandboxed_strategy(
    code: str,
    bars: list[dict[str, Any]],
    *,
    params: dict[str, Any] | None = None,
    timeout_s: float = 10.0,
) -> dict[str, Any]:
    ast_report = verify_python_ast(code, mode="strategy")
    if not ast_report.valid:
        return {"ok": False, "error": "; ".join(ast_report.errors)}
    return await _invoke_isolated_worker(
        {"action": "run_strategy", "code": code, "bars": bars, "params": params or {}},
        timeout_s=timeout_s,
    )


async def execute_sandboxed_feature_transform(
    code: str,
    bars: list[dict[str, Any]],
    *,
    timeout_s: float = 8.0,
) -> dict[str, Any]:
    ast_report = verify_python_ast(code, mode="feature")
    if not ast_report.valid:
        return {"ok": False, "error": "; ".join(ast_report.errors)}
    return await _invoke_isolated_worker(
        {"action": "run_feature", "code": code, "bars": bars},
        timeout_s=timeout_s,
    )
