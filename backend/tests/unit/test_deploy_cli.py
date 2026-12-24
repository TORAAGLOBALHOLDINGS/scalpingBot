"""Unit tests for ``scripts/scalper-deploy.sh`` Docker / Podman Compose deployment CLI."""

from __future__ import annotations

import base64
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
DEPLOY_SCRIPT = REPO_ROOT / "scripts" / "scalper-deploy.sh"


def _parse_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        out[k.strip()] = v.strip()
    return out


@pytest.fixture
def temp_project(tmp_path: Path) -> tuple[Path, Path]:
    """Create an isolated project root with templates, compose files, and a fake docker binary."""
    proj = tmp_path / "proj"
    (proj / "env").mkdir(parents=True)
    for name in (
        ".env.example",
        "docker-compose.yml",
        "docker-compose.dev.yml",
        "docker-compose.prod.yml",
    ):
        shutil.copy2(REPO_ROOT / name, proj / name)
    for tpl in (REPO_ROOT / "env").glob("*.env.example"):
        shutil.copy2(tpl, proj / "env" / tpl.name)

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    cmd_log = tmp_path / "docker_calls.log"
    fake_docker = bin_dir / "docker"
    fake_docker.write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$*" >> "{cmd_log}"\n'
        'if [[ "${1:-}" == "compose" && "${2:-}" == "version" ]]; then\n'
        '  echo "Docker Compose version v2.29.0-fake"\n'
        "  exit 0\n"
        "fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    fake_docker.chmod(0o755)
    return proj, cmd_log


def _run_deploy(
    proj: Path,
    *args: str,
    bin_dir: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["SCALPER_PROJECT_ROOT"] = str(proj)
    if bin_dir is not None:
        env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
    bash_bin = shutil.which("bash") or "/bin/bash"
    return subprocess.run(  # noqa: S603
        [bash_bin, str(DEPLOY_SCRIPT), *args],
        cwd=proj,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def test_init_dev_with_mt5_generates_0600_secrets_and_disables_live_trading(
    temp_project: tuple[Path, Path],
) -> None:
    proj, _ = temp_project
    bin_dir = proj.parent / "bin"

    res = _run_deploy(proj, "--runtime", "docker", "--env", "dev", "--mt5", "init", bin_dir=bin_dir)
    assert res.returncode == 0, res.stderr

    dot_env = proj / ".env"
    app_env = proj / "env" / "local.env"
    assert dot_env.exists() and app_env.exists()
    assert stat.S_IMODE(dot_env.stat().st_mode) == 0o600
    assert stat.S_IMODE(app_env.stat().st_mode) == 0o600

    d_vars = _parse_env_file(dot_env)
    a_vars = _parse_env_file(app_env)

    assert d_vars["SCALPER_ENV_FILE"] == "env/local.env"
    assert d_vars["POSTGRES_PASSWORD"] != "change-me" and len(d_vars["POSTGRES_PASSWORD"]) >= 32
    assert d_vars["REDIS_PASSWORD"] != "change-me" and len(d_vars["REDIS_PASSWORD"]) >= 32
    assert len(d_vars["MT5_BRIDGE_TOKEN"]) >= 32
    assert len(d_vars["MT5_VNC_PASSWORD"]) >= 16
    assert a_vars["SCALPER_MT5_BRIDGE_TOKEN"] == d_vars["MT5_BRIDGE_TOKEN"]

    # Master key must decode to exact 32 bytes for AES-256-GCM KeyRing
    master_raw = base64.b64decode(a_vars["SCALPER_CREDENTIALS_MASTER_KEY"], validate=True)
    assert len(master_raw) == 32

    # Safety invariant: live trading OFF by default
    assert a_vars["SCALPER_LIVE_TRADING_ENABLED"] == "false"
    assert a_vars["SCALPER_OPTIONS_LIVE_TRADING_ENABLED"] == "false"

    pf = _run_deploy(
        proj, "--runtime", "docker", "--env", "dev", "--mt5", "preflight", bin_dir=bin_dir
    )
    assert pf.returncode == 0, pf.stderr


def test_init_prod_and_preflight_enforce_domain_and_32_byte_master_key(
    temp_project: tuple[Path, Path],
) -> None:
    proj, _ = temp_project
    bin_dir = proj.parent / "bin"

    # Without --domain, SCALPER_DOMAIN remains app.example.com and prod preflight must fail
    r_init = _run_deploy(proj, "--runtime", "docker", "--env", "prod", "init", bin_dir=bin_dir)
    assert r_init.returncode == 0, r_init.stderr

    pf_placeholder = _run_deploy(
        proj, "--runtime", "docker", "--env", "prod", "preflight", bin_dir=bin_dir
    )
    assert pf_placeholder.returncode != 0
    assert "SCALPER_DOMAIN" in pf_placeholder.stderr

    # Re-run init with --domain -> preflight succeeds
    r_dom = _run_deploy(
        proj,
        "--runtime",
        "docker",
        "--env",
        "prod",
        "init",
        "--domain",
        "trade.toraaglobal.org",
        bin_dir=bin_dir,
    )
    assert r_dom.returncode == 0, r_dom.stderr

    a_vars = _parse_env_file(proj / "env" / "production.env")
    assert a_vars["SCALPER_CORS_ORIGINS"] == '["https://trade.toraaglobal.org"]'
    assert a_vars["SCALPER_FRONTEND_BASE_URL"] == "https://trade.toraaglobal.org"
    assert a_vars["SCALPER_LIVE_TRADING_ENABLED"] == "false"
    assert a_vars["SCALPER_OPTIONS_LIVE_TRADING_ENABLED"] == "false"

    pf_ok = _run_deploy(proj, "--runtime", "docker", "--env", "prod", "preflight", bin_dir=bin_dir)
    assert pf_ok.returncode == 0, pf_ok.stderr

    # Corrupt SCALPER_CREDENTIALS_MASTER_KEY to 16 bytes -> prod preflight must reject
    prod_env_path = proj / "env" / "production.env"
    bad_b64 = base64.b64encode(b"x" * 16).decode("ascii")
    lines = [
        f"SCALPER_CREDENTIALS_MASTER_KEY={bad_b64}"
        if line.startswith("SCALPER_CREDENTIALS_MASTER_KEY=")
        else line
        for line in prod_env_path.read_text(encoding="utf-8").splitlines()
    ]
    prod_env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    pf_bad_key = _run_deploy(
        proj, "--runtime", "docker", "--env", "prod", "preflight", bin_dir=bin_dir
    )
    assert pf_bad_key.returncode != 0
    assert "32 bytes" in pf_bad_key.stderr


def test_compose_commands_low_mem_build_cli_and_volume_wipe_guard(
    temp_project: tuple[Path, Path],
) -> None:
    proj, cmd_log = temp_project
    bin_dir = proj.parent / "bin"

    assert (
        _run_deploy(
            proj, "--runtime", "docker", "--env", "dev", "--mt5", "init", bin_dir=bin_dir
        ).returncode
        == 0
    )
    cmd_log.write_text("", encoding="utf-8")

    # --low-mem up must build services one-by-one (including mt5-bridge) then run `up -d`
    r_up = _run_deploy(
        proj,
        "--runtime",
        "docker",
        "--env",
        "dev",
        "--mt5",
        "--low-mem",
        "up",
        bin_dir=bin_dir,
    )
    assert r_up.returncode == 0, r_up.stderr
    calls = cmd_log.read_text(encoding="utf-8").splitlines()
    for svc in ("api", "engine", "options-engine", "worker", "frontend", "mt5-bridge"):
        assert any(c.endswith(f"--profile mt5 build {svc}") for c in calls), calls
    assert any(c.endswith("--profile mt5 up -d") for c in calls), calls

    # `cli` forwards arguments into `exec -T api python -m scalper.cli ...`
    r_cli = _run_deploy(
        proj,
        "--runtime",
        "docker",
        "cli",
        "backfill",
        "--symbol",
        "BTC/USD",
        "--days",
        "7",
        bin_dir=bin_dir,
    )
    assert r_cli.returncode == 0, r_cli.stderr
    assert (
        "exec -T api python -m scalper.cli backfill --symbol BTC/USD --days 7"
        in cmd_log.read_text(encoding="utf-8")
    )

    # `down --volumes` MUST refuse without `--confirm-wipe`
    r_down_blocked = _run_deploy(proj, "--runtime", "docker", "down", "--volumes", bin_dir=bin_dir)
    assert r_down_blocked.returncode != 0
    assert "--confirm-wipe" in r_down_blocked.stderr

    r_down_confirmed = _run_deploy(
        proj,
        "--runtime",
        "docker",
        "down",
        "--volumes",
        "--confirm-wipe",
        bin_dir=bin_dir,
    )
    assert r_down_confirmed.returncode == 0, r_down_confirmed.stderr
    assert "down --volumes --remove-orphans" in cmd_log.read_text(encoding="utf-8")
