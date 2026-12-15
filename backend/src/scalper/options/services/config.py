"""Options account configuration (risk profile) and watchlist persistence.

Independent of scalping ``BotConfig``. The default profile (``account_id IS NULL``) is created
lazily from ``scalper.options.defaults.DEFAULT_RISK_PROFILE``.
"""

from __future__ import annotations

import re
import uuid
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from scalper.core.audit import record_audit
from scalper.core.errors import AppError
from scalper.db.models.identity import User
from scalper.options.defaults import DEFAULT_RISK_PROFILE, DEFAULT_WATCHLIST
from scalper.options.domain.enums import OptionsAccountType
from scalper.options.paper.broker import OptionsPaperBroker
from scalper.options.persistence.models import OptionsRiskProfile, OptionsWatchlistItem

_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_SYMBOL = re.compile(r"^[A-Z][A-Z0-9.]{0,9}$")
MAX_WATCHLIST = 30

EDITABLE_FIELDS: tuple[str, ...] = tuple(DEFAULT_RISK_PROFILE)
PAPER_MAX_TRADES_PREF_KEY = "options_max_paper_trades_per_day"


def normalize_symbols(raw: list[str]) -> list[str]:
    out: list[str] = []
    for s in raw:
        sym = s.strip().upper()
        if not _SYMBOL.match(sym):
            raise AppError(422, "invalid_symbol", f"Invalid underlying symbol: {s!r}")
        if sym not in out:
            out.append(sym)
    if len(out) > MAX_WATCHLIST:
        raise AppError(422, "too_many_symbols", f"At most {MAX_WATCHLIST} symbols are allowed")
    return out


def validate_profile_values(values: dict[str, Any]) -> None:
    """Cross-field validation in addition to DB CHECK constraints (clear 422 messages)."""
    for key in ("trading_start", "trading_end", "force_exit_time"):
        if not _HHMM.match(str(values[key])):
            raise AppError(422, "invalid_time", f"{key} must be HH:MM (24h)")
    if not values["trading_start"] < values["trading_end"] <= values["force_exit_time"]:
        raise AppError(
            422,
            "invalid_trading_window",
            "Require trading_start < trading_end <= force_exit_time.",
        )
    try:
        ZoneInfo(str(values["timezone"]))
    except (ZoneInfoNotFoundError, ValueError):
        raise AppError(422, "invalid_timezone", "Unknown timezone") from None
    rights = values["allowed_rights"]
    if not rights or any(r not in {"call", "put"} for r in rights):
        raise AppError(
            422, "invalid_rights", "allowed_rights must be a non-empty subset of call/put"
        )
    if not values["allowed_underlyings"]:
        raise AppError(422, "invalid_underlyings", "At least one underlying is required")
    if values["min_dte"] > values["max_dte"]:
        raise AppError(422, "invalid_dte_range", "min_dte must be <= max_dte")
    if values["preferred_premium_min"] > values["preferred_premium_max"]:
        raise AppError(
            422,
            "invalid_preferred_premium",
            "preferred_premium_min must be <= preferred_premium_max",
        )
    if values["max_premium_per_trade"] > values["starting_capital"]:
        raise AppError(
            422,
            "premium_exceeds_capital",
            "max_premium_per_trade cannot exceed starting_capital",
        )
    if values["preferred_premium_max"] > values["max_premium_per_trade"]:
        raise AppError(
            422,
            "preferred_exceeds_max",
            "preferred_premium_max cannot exceed max_premium_per_trade",
        )
    if values["max_daily_loss"] > values["starting_capital"]:
        raise AppError(422, "daily_loss_exceeds_capital", "max_daily_loss exceeds starting capital")
    if values["min_dte"] == 0 and not values["allow_0dte"]:
        raise AppError(422, "zero_dte_disabled", "min_dte = 0 requires allow_0dte = true")


def build_risk_profile_debit_note(p: OptionsRiskProfile) -> str:
    """Build operator-facing contract debit & proportional loss-cap coherence guidance."""
    quoted = p.max_premium_per_trade / Decimal(100)
    base_note = (
        f"Premium limits are TOTAL debits per contract (quoted price x 100). "
        f"${p.max_premium_per_trade:.2f} max debit = quoted premium <= ${quoted:.2f}."
    )
    rt_fees = (
        Decimal(str(p.commission_per_contract_open))
        + Decimal(str(p.commission_per_contract_close))
        + (Decimal(str(p.fees_per_contract)) * Decimal(2))
    )
    eff_debit_at_30pct_stop = max(
        Decimal(0), (Decimal(str(p.max_loss_per_trade)) - rt_fees) / Decimal("0.30")
    )
    if eff_debit_at_30pct_stop < Decimal(str(p.max_premium_per_trade)) * Decimal("0.50"):
        eff_quoted = eff_debit_at_30pct_stop / Decimal(100)
        return (
            f"{base_note} Coherence Warning: max_loss_per_trade (${p.max_loss_per_trade:.2f}) "
            f"with ${rt_fees:.2f} round-trip fees caps effective contract debit to "
            f"~${eff_debit_at_30pct_stop:.2f} (quoted <= ${eff_quoted:.2f}) at a 30% stop — "
            f"raise max_loss_per_trade proportionally if targeting ATM contracts up to "
            f"${p.max_premium_per_trade:.2f}."
        )
    return base_note


class OptionsConfigService:
    def __init__(self, db: AsyncSession, *, ip: str | None = None, request_id: str | None = None):
        self.db = db
        self.ip = ip
        self.request_id = request_id

    @staticmethod
    def get_max_paper_trades_per_day(user: User) -> int | None:
        raw = (user.preferences or {}).get(PAPER_MAX_TRADES_PREF_KEY)
        if raw is None or raw == "":
            return None
        try:
            val = int(raw)
        except (TypeError, ValueError):
            return None
        return val if 0 <= val <= 100 else None

    async def get_default_profile(self, user: User) -> OptionsRiskProfile:
        prof = (
            await self.db.execute(
                select(OptionsRiskProfile).where(
                    OptionsRiskProfile.user_id == user.id,
                    OptionsRiskProfile.account_id.is_(None),
                )
            )
        ).scalar_one_or_none()
        if prof is not None:
            prof.max_paper_trades_per_day = self.get_max_paper_trades_per_day(user)  # type: ignore[attr-defined]
            return prof
        values = dict(DEFAULT_RISK_PROFILE)
        values["account_type"] = OptionsAccountType(str(values["account_type"]))
        prof = OptionsRiskProfile(user_id=user.id, account_id=None, version=1, **values)
        self.db.add(prof)
        await self.db.commit()
        await self.db.refresh(prof)
        prof.max_paper_trades_per_day = self.get_max_paper_trades_per_day(user)  # type: ignore[attr-defined]
        return prof

    async def update_default_profile(
        self, user: User, updates: dict[str, Any]
    ) -> OptionsRiskProfile:
        updates_copy = dict(updates)
        has_paper_cap = "max_paper_trades_per_day" in updates_copy
        raw_paper_cap = updates_copy.pop("max_paper_trades_per_day", None)
        paper_cap: int | None = None
        if has_paper_cap and raw_paper_cap is not None:
            paper_cap = int(raw_paper_cap)
            if not (0 <= paper_cap <= 100):
                raise AppError(
                    422,
                    "invalid_paper_trade_cap",
                    "max_paper_trades_per_day must be between 0 and 100 (or null).",
                )

        prof = await self.get_default_profile(user)
        merged = {k: getattr(prof, k) for k in EDITABLE_FIELDS}
        merged.update(updates_copy)
        merged["allowed_underlyings"] = normalize_symbols(list(merged["allowed_underlyings"]))
        merged["allowed_rights"] = sorted({str(r).lower() for r in merged["allowed_rights"]})
        validate_profile_values(merged)
        changed = sorted(k for k in updates_copy if getattr(prof, k) != merged[k])
        for k in EDITABLE_FIELDS:
            val = merged[k]
            if k == "account_type":
                val = OptionsAccountType(str(val))
            setattr(prof, k, val)

        if has_paper_cap:
            prev_cap = self.get_max_paper_trades_per_day(user)
            if prev_cap != paper_cap:
                prefs = dict(user.preferences or {})
                if paper_cap is None:
                    prefs.pop(PAPER_MAX_TRADES_PREF_KEY, None)
                else:
                    prefs[PAPER_MAX_TRADES_PREF_KEY] = paper_cap
                user.preferences = prefs
                flag_modified(user, "preferences")
                changed.append("max_paper_trades_per_day")

        await OptionsPaperBroker.sync_starting_capital(
            self.db,
            user.id,
            Decimal(str(merged["starting_capital"])),
            timezone=str(merged["timezone"]),
        )

        if changed:
            prof.version = prof.version + 1
            record_audit(
                self.db,
                action="options.risk_profile.update",
                user_id=user.id,
                entity_type="options_risk_profile",
                entity_id=prof.id,
                ip_address=self.ip,
                request_id=self.request_id,
                details={"changed_fields": changed, "version": prof.version},
            )
        await self.db.commit()
        await self.db.refresh(prof)
        prof.max_paper_trades_per_day = self.get_max_paper_trades_per_day(user)  # type: ignore[attr-defined]
        return prof

    async def get_watchlist(self, user: User) -> list[str]:
        rows = (
            await self.db.execute(
                select(OptionsWatchlistItem)
                .where(OptionsWatchlistItem.user_id == user.id)
                .order_by(OptionsWatchlistItem.sort_order, OptionsWatchlistItem.symbol)
            )
        ).scalars()
        symbols = [r.symbol for r in rows]
        if symbols:
            return symbols
        return await self.set_watchlist(user, list(DEFAULT_WATCHLIST), audit=False)

    async def set_watchlist(
        self, user: User, symbols: list[str], *, audit: bool = True
    ) -> list[str]:
        clean = normalize_symbols(symbols)
        if not clean:
            raise AppError(422, "empty_watchlist", "The watchlist needs at least one symbol")
        await self.db.execute(
            delete(OptionsWatchlistItem).where(OptionsWatchlistItem.user_id == user.id)
        )
        for i, sym in enumerate(clean):
            self.db.add(
                OptionsWatchlistItem(id=uuid.uuid4(), user_id=user.id, symbol=sym, sort_order=i)
            )
        if audit:
            record_audit(
                self.db,
                action="options.watchlist.update",
                user_id=user.id,
                entity_type="options_watchlist",
                ip_address=self.ip,
                request_id=self.request_id,
                details={"symbols": clean},
            )
        await self.db.commit()
        return clean
