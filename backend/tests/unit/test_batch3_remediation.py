"""Unit tests for Batch 3 remediation (B3-1 & B3-2):
- Non-blocking per-bot event mailboxes & book coalescing in BotSupervisor (slow Bot A causes
  zero WS stall and zero head-of-line blocking on fast Bot B)
- NotificationDispatcher user-preference honoring & SSRF webhook protection
- age-encrypted PostgreSQL + ml_artifacts backup & restore scripts (.pgpass argv hygiene,
  mandatory .sha256 verification, tamper rejection, and full artifact round-trip)
- Removal of dead domain/order_state.py and Alertmanager + ScalperWorkerDown configuration
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from scalper.core.email import MemoryEmailSender
from scalper.core.notifications import (
    NotificationDispatcher,
    NotificationEvent,
    is_safe_webhook_url,
)
from scalper.db.models import User
from scalper.exchanges.rules import default_product_rules
from scalper.execution.order_manager import OrderResult
from scalper.marketdata.health import FeedHealth
from scalper.marketdata.models import Candle, TradeEvent
from scalper.marketdata.orderbook import OrderBook
from scalper.paper.supervisor import BotSupervisor, _ManagedBot

REPO_ROOT = Path(__file__).resolve().parents[3]


class _StubRunner:
    def __init__(self, *, delay_s: float = 0.0) -> None:
        self.delay_s = delay_s
        self.book_calls: list[datetime] = []
        self.finished_at: float | None = None

    async def on_trade(self, db: object, ev: TradeEvent) -> list[OrderResult]:
        _ = (db, ev)
        return []

    async def on_book(self, db: object, now: datetime | None = None) -> OrderResult | None:
        _ = db
        if self.delay_s > 0:
            await asyncio.sleep(self.delay_s)
        self.book_calls.append(now or datetime.now(UTC))
        self.finished_at = time.perf_counter()
        return None

    async def on_candle(
        self, db: object, candle: Candle, *, now: datetime | None = None
    ) -> OrderResult | None:
        _ = (db, candle, now)
        return None


class _DummySessionCtx:
    async def __aenter__(self) -> object:
        return object()

    async def __aexit__(self, *_exc: object) -> None:
        return None


@pytest.mark.asyncio
async def test_supervisor_per_bot_mailboxes_prevent_ws_stalls_and_coalesce_book_ticks() -> None:
    sup = BotSupervisor(
        exchange="coinbase",
        symbol="BTC/USD",
        sessions=lambda: _DummySessionCtx(),  # type: ignore[arg-type,return-value]
        book=OrderBook("BTC/USD"),
        health=FeedHealth("BTC/USD"),
        rules=default_product_rules("BTC/USD"),
    )
    slow_runner = _StubRunner(delay_s=0.35)
    fast_runner = _StubRunner(delay_s=0.0)

    id_slow, id_fast = uuid.uuid4(), uuid.uuid4()
    m_slow = _ManagedBot(runner=slow_runner)  # type: ignore[arg-type]
    m_fast = _ManagedBot(runner=fast_runner)  # type: ignore[arg-type]
    m_slow.tasks.append(asyncio.create_task(sup._bot_event_worker(id_slow, m_slow)))
    m_fast.tasks.append(asyncio.create_task(sup._bot_event_worker(id_fast, m_fast)))
    sup._bots[id_slow] = m_slow
    sup._bots[id_fast] = m_fast

    try:
        t0 = time.perf_counter()
        base_ts = datetime(2026, 12, 8, 0, 0, tzinfo=UTC)
        # Push initial book tick — must return immediately without waiting 350ms for slow_runner!
        await sup.on_book(base_ts)
        ws_dispatch_ms = (time.perf_counter() - t0) * 1000.0
        assert ws_dispatch_ms < 60.0

        # Push 10 rapid L2 updates while slow_runner is mid-flight -> coalesces to latest timestamp
        for sec in range(1, 11):
            await sup.on_book(base_ts.replace(second=sec))

        await asyncio.sleep(0.03)
        # Fast bot has already processed ticks while slow bot is still in its 350ms REST wait!
        assert fast_runner.finished_at is not None
        assert (fast_runner.finished_at - t0) < 0.15
        assert len(slow_runner.book_calls) == 0

        await sup.flush(max_wait_s=2.0)
        # Slow bot ran initial tick + 1 coalesced latest tick (2 total instead of 11!)
        assert len(slow_runner.book_calls) == 2
        assert slow_runner.book_calls[-1] == base_ts.replace(second=10)
    finally:
        await m_slow.shutdown()
        await m_fast.shutdown()


@pytest.mark.asyncio
async def test_notification_dispatcher_preferences_and_ssrf_protection() -> None:
    assert is_safe_webhook_url("https://alerts.example.com/hooks/scalper") is True
    assert is_safe_webhook_url("http://alerts.example.com/hooks/scalper") is False
    assert is_safe_webhook_url("https://localhost:8443/hook") is False
    assert is_safe_webhook_url("https://127.0.0.1/hook") is False
    assert is_safe_webhook_url("https://169.254.169.254/latest/meta-data") is False
    assert is_safe_webhook_url("https://10.0.0.12/internal") is False

    uid = uuid.uuid4()
    active_user = User(
        id=uid,
        email="trader@example.com",
        password_hash="x",
        is_active=True,
        preferences={"alert_webhook_url": "https://hooks.example.com/scalper"},
    )
    fake_db = AsyncMock()
    fake_db.get = AsyncMock(return_value=active_user)

    received_webhooks: list[bytes] = []

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        received_webhooks.append(request.content)
        return httpx.Response(200, json={"ok": True})

    mailer = MemoryEmailSender()
    async with httpx.AsyncClient(transport=httpx.MockTransport(_mock_handler)) as client:
        dispatcher = NotificationDispatcher(email_sender=mailer, http_client=client)
        res = await dispatcher.notify_user(
            fake_db,
            user_id=uid,
            event=NotificationEvent(
                event_type="kill_switch_activated",
                title="Kill Switch Engaged",
                message="User emergency stop triggered",
            ),
        )
        assert res == {"email": True, "webhook": True}
        assert len(mailer.outbox) == 1
        assert "Kill Switch Engaged" in mailer.outbox[0].subject
        assert len(received_webhooks) == 1

        # Opting out of email_alerts + unsafe SSRF webhook skips both safely
        active_user.preferences = {
            "email_alerts": False,
            "alert_webhook_url": "https://127.0.0.1/ssrf",
        }
        res2 = await dispatcher.notify_user(
            fake_db,
            user_id=uid,
            event=NotificationEvent(
                event_type="bot_halted",
                title="Daily Loss Halt",
                message="Halted",
            ),
        )
        assert res2 == {"email": False, "webhook": False}
        assert len(mailer.outbox) == 1
        assert len(received_webhooks) == 1


def test_encrypted_backup_and_restore_scripts_enforce_age_pgpass_checksum_and_ml_artifacts(
    tmp_path: Path,
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    backup_dir = tmp_path / "backups"
    src_ml = tmp_path / "src_models"
    src_ml.mkdir()
    (src_ml / "btc_scalper_meta_v1.json").write_text('{"format":"scalper_ml_bundle_v1"}')
    dst_ml = tmp_path / "restored_models"
    age_key = tmp_path / "backup.agekey"
    age_key.write_text("AGE-SECRET-KEY-1TESTKEY")
    argv_log = tmp_path / "argv.log"
    pgpass_log = tmp_path / "pgpass.log"

    # Mock pg_dump: records argv & PGPASSFILE contents so we can assert zero secret leak in argv
    pg_dump_mock = bin_dir / "pg_dump"
    pg_dump_mock.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        f'echo "pg_dump $*" >> "{argv_log}"\n'
        f'cat "${{PGPASSFILE}}" >> "{pgpass_log}"\n'
        'out=""\n'
        'for arg in "$@"; do\n'
        '  case "$arg" in --file=*) out="${arg#--file=}" ;; esac\n'
        "done\n"
        'printf "PGDMP_MOCK_ARCHIVE\\n" > "$out"\n'
    )
    pg_dump_mock.chmod(0o755)

    # Mock pg_restore: returns 12 TOC lines for --list, or verifies PGPASSFILE + dump on restore
    pg_restore_mock = bin_dir / "pg_restore"
    pg_restore_mock.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'if [[ "$1" == "--list" ]]; then\n'
        '  for i in $(seq 1 12); do echo "toc_entry_$i"; done\n'
        "  exit 0\n"
        "fi\n"
        f'echo "pg_restore $*" >> "{argv_log}"\n'
        f'cat "${{PGPASSFILE}}" >> "{pgpass_log}"\n'
    )
    pg_restore_mock.chmod(0o755)

    # Deterministic mock `age` stream cipher (XOR/prefix wrapper) for self-contained unit testing
    age_mock = bin_dir / "age"
    age_mock.write_text(
        "#!/usr/bin/env python3\n"
        "import sys\n"
        "MAGIC = b'AGE_MOCK_V1\\n'\n"
        "args = sys.argv[1:]\n"
        "if '-r' in args:\n"
        "    data = sys.stdin.buffer.read()\n"
        "    sys.stdout.buffer.write(MAGIC + bytes(b ^ 0x5A for b in data))\n"
        "elif '-d' in args:\n"
        "    path = args[-1]\n"
        "    raw = open(path, 'rb').read()\n"
        "    assert raw.startswith(MAGIC), 'not an age archive'\n"
        "    sys.stdout.buffer.write(bytes(b ^ 0x5A for b in raw[len(MAGIC):]))\n"
        "else:\n"
        "    sys.exit(2)\n"
    )
    age_mock.chmod(0o755)

    encoded_pw = "MyTopSecret%2FPass%3A99"
    base_env = {
        **os.environ,
        "PGURL": f"postgresql://scalper:{encoded_pw}@127.0.0.1:5432/scalper",
        "TARGET_PGURL": f"postgresql://scalper:{encoded_pw}@127.0.0.1:5432/scalper_restore",
        "BACKUP_DIR": str(backup_dir),
        "ML_ARTIFACTS_DIR": str(src_ml),
        "PG_DUMP_BIN": str(pg_dump_mock),
        "PG_RESTORE_BIN": str(pg_restore_mock),
        "AGE_BIN": str(age_mock),
        "PYTHON_BIN": sys.executable,
    }

    backup_script = str(REPO_ROOT / "scripts/backup-postgres.sh")
    restore_script = str(REPO_ROOT / "scripts/restore-postgres.sh")

    # 1. Missing AGE_RECIPIENT fails closed by default
    unenc_fail = subprocess.run(  # noqa: S603
        [backup_script], env=base_env, capture_output=True, text=True
    )
    assert unenc_fail.returncode != 0
    assert "AGE_RECIPIENT is required" in unenc_fail.stderr

    # 2. Encrypted backup succeeds, hides password from argv, and writes .tar.age + .sha256
    enc_env = {
        **base_env,
        "AGE_RECIPIENT": "age1ql3z7hjy54pw3hyww5ayyfg7zqgvc7w3j2elw8zmrj2kg5sfn9aqmcac8p",
    }
    ok_backup = subprocess.run(  # noqa: S603
        [backup_script], env=enc_env, capture_output=True, text=True
    )
    assert ok_backup.returncode == 0, ok_backup.stderr

    archives = list(backup_dir.glob("scalper_*.tar.age"))
    assert len(archives) == 1
    archive_file = archives[0]
    sha_file = Path(f"{archive_file}.sha256")
    assert sha_file.is_file()
    assert archive_file.read_bytes().startswith(b"AGE_MOCK_V1\n")

    # Verify password NEVER appeared in pg_dump argv, only in 0600 PGPASSFILE!
    logged_argv = argv_log.read_text()
    assert "MyTopSecret" not in logged_argv
    assert encoded_pw not in logged_argv
    assert "MyTopSecret/Pass\\:99" in pgpass_log.read_text()

    # 3. Restore fails closed if .sha256 sidecar is missing
    saved_sha = sha_file.read_text()
    sha_file.unlink()
    restore_env = {
        **base_env,
        "CONFIRM_RESTORE": "YES",
        "AGE_IDENTITY_FILE": str(age_key),
        "ML_ARTIFACTS_DIR": str(dst_ml),
    }
    no_sha = subprocess.run(  # noqa: S603
        [restore_script, str(archive_file)], env=restore_env, capture_output=True, text=True
    )
    assert no_sha.returncode != 0
    assert "Missing mandatory SHA-256" in no_sha.stderr

    # 4. Restore fails closed if archive bytes are tampered
    sha_file.write_text("0" * 64 + f"  {archive_file.name}\n")
    bad_sha = subprocess.run(  # noqa: S603
        [restore_script, str(archive_file)], env=restore_env, capture_output=True, text=True
    )
    assert bad_sha.returncode != 0
    assert "SHA-256 checksum mismatch" in bad_sha.stderr

    # 5. Valid checksum + age identity decrypts and restores DB + ml_artifacts cleanly
    sha_file.write_text(saved_sha)
    ok_restore = subprocess.run(  # noqa: S603
        [restore_script, str(archive_file)], env=restore_env, capture_output=True, text=True
    )
    assert ok_restore.returncode == 0, ok_restore.stderr
    assert (dst_ml / "btc_scalper_meta_v1.json").read_text() == '{"format":"scalper_ml_bundle_v1"}'
    assert "MyTopSecret" not in argv_log.read_text()


def test_dead_order_state_deleted_and_alertmanager_wired() -> None:
    assert not (REPO_ROOT / "backend/src/scalper/domain/order_state.py").exists()
    alerts_yml = (REPO_ROOT / "infra/prometheus/alerts.yml").read_text()
    assert "ScalperWorkerDown" in alerts_yml
    prom_yml = (REPO_ROOT / "infra/prometheus/prometheus.yml").read_text()
    assert "alertmanager:9093" in prom_yml
    compose_prod = (REPO_ROOT / "docker-compose.prod.yml").read_text()
    assert "alertmanager:" in compose_prod
    assert (REPO_ROOT / "infra/alertmanager/alertmanager.yml").is_file()
