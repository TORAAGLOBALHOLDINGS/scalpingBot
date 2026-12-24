"""Automated preflight validation and triple-gate enforcement for ``sandbox`` and ``live`` bots.

Live trading triple gate (PROJECT_SPEC §10 & IMPLEMENTATION_PLAN D12):
1. Deployment flag ``SCALPER_LIVE_TRADING_ENABLED=true`` (OFF by default everywhere; valid
   only when ``SCALPER_APP_ENV=production``).
2. Explicit, recorded user confirmation on the bot (``live_confirmed_at``, ``live_confirmed_ip``)
   with exact phrase ``I UNDERSTAND LIVE TRADING RISKS``.
3. Automated live preflight against the real exchange:
   - Kill switch inactive (global / user / bot)
   - Active ``ExchangeAccount`` with decryptable credentials
   - Live ``key_permissions`` check: ``can_view ∧ can_trade ∧ (can_transfer is False)``
     (transfer-capable keys are immediately marked ``INVALID``)
   - Live ``ProductRules`` check: spot product online & ``trading_enabled``
   - Live balance check: ``available_quote >= max(quote_min_size, $10)``
   - Active ``BotConfig`` within sane live risk guardrails
   - Zero unresolved (``UNKNOWN`` / ``PENDING_SUBMIT`` / ``SUBMITTED``) orders
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.accounting.fees import FeeModel, Liquidity, round_trip_cost
from scalper.core.config import Settings
from scalper.core.errors import AppError
from scalper.core.money import plain
from scalper.db.models import (
    ApiCredential,
    Bot,
    BotConfig,
    ExchangeAccount,
    ModelVersion,
    Order,
    Strategy,
)
from scalper.domain.enums import (
    ExchangeAccountStatus,
    ExchangeEnvironment,
    ModelStatus,
    TradingMode,
)
from scalper.exchanges.base import (
    AccountAdapterFactory,
    ExchangeError,
    FeeTier,
    ProductCatalog,
    ProductRules,
    assess_permissions,
)
from scalper.exchanges.service import FIELD_KEY, FIELD_SECRET
from scalper.exchanges.snapshots import upsert_balance_snapshots
from scalper.execution.state_machine import UNRESOLVED_STATES
from scalper.instruments.registry import get_instrument_registry
from scalper.risk import kill_switch as ks
from scalper.security.crypto import KeyRing
from scalper.strategies.registry import get_strategy

LIVE_CONFIRMATION_PHRASE = "I UNDERSTAND LIVE TRADING RISKS"
MIN_PREFLIGHT_QUOTE_USD = Decimal("10")


@dataclass(frozen=True, slots=True)
class PreflightCheck:
    name: str
    passed: bool
    message: str

    def to_json(self) -> dict[str, Any]:
        return {"name": self.name, "passed": self.passed, "message": self.message}


@dataclass(frozen=True, slots=True)
class PreflightReport:
    target_mode: TradingMode
    ready: bool
    checks: tuple[PreflightCheck, ...]
    fee_tier: FeeTier | None
    product_rules: ProductRules | None
    available_quote: Decimal | None
    available_base: Decimal | None
    checked_at: datetime

    @property
    def failure_messages(self) -> list[str]:
        return [f"{c.name}: {c.message}" for c in self.checks if not c.passed]

    def to_json(self) -> dict[str, Any]:
        return {
            "target_mode": self.target_mode.value,
            "ready": self.ready,
            "checks": [c.to_json() for c in self.checks],
            "fee_tier": self.fee_tier.as_json() if self.fee_tier is not None else None,
            "available_quote": (
                plain(self.available_quote) if self.available_quote is not None else None
            ),
            "available_base": (
                plain(self.available_base) if self.available_base is not None else None
            ),
            "checked_at": self.checked_at.isoformat(),
        }


async def decrypt_account_credentials(
    db: AsyncSession,
    keyring: KeyRing,
    *,
    account_id: uuid.UUID,
    user_id: uuid.UUID,
) -> tuple[ExchangeAccount, str, str]:
    acct = (
        await db.execute(
            select(ExchangeAccount).where(
                ExchangeAccount.id == account_id,
                ExchangeAccount.user_id == user_id,
            )
        )
    ).scalar_one_or_none()
    if acct is None or acct.status is ExchangeAccountStatus.REVOKED:
        raise AppError(404, "exchange_account_not_found", "Exchange account not found")
    if acct.status is not ExchangeAccountStatus.ACTIVE:
        raise AppError(
            409,
            "exchange_account_inactive",
            f"Exchange account status is '{acct.status.value}'; revalidate credentials first.",
        )

    cred = (
        await db.execute(select(ApiCredential).where(ApiCredential.exchange_account_id == acct.id))
    ).scalar_one_or_none()
    if cred is None or cred.revoked_at is not None or not cred.key_ciphertext:
        raise AppError(409, "credentials_revoked", "Exchange credentials have been revoked")

    opened = keyring.open_record(
        str(acct.id),
        cred.data_key_wrapped,
        cred.master_key_version,
        {FIELD_KEY: cred.key_ciphertext, FIELD_SECRET: cred.secret_ciphertext},
    )
    return acct, opened[FIELD_KEY], opened[FIELD_SECRET]


CatalogFactory = Callable[[str, ExchangeEnvironment], ProductCatalog]


async def run_preflight(
    db: AsyncSession,
    *,
    bot: Bot,
    target_mode: TradingMode,
    settings: Settings,
    keyring: KeyRing,
    account_factory: AccountAdapterFactory,
    catalog_factory: CatalogFactory,
    require_confirmation: bool = True,
) -> PreflightReport:
    """Execute all live/sandbox readiness checks against PostgreSQL and the exchange."""
    now = datetime.now(UTC)
    checks: list[PreflightCheck] = []
    require_live = target_mode is TradingMode.LIVE

    # 1. Global deployment flag, per-instrument live validation & explicit confirmation (LIVE only)
    inst_reg = get_instrument_registry()
    inst = inst_reg.get_by_symbol(bot.symbol, exchange=bot.exchange)
    strat_row = await db.get(Strategy, bot.strategy_id)
    strat_spec = get_strategy(strat_row.code) if strat_row is not None else None
    if inst is not None and strat_spec is not None:
        compat, incompat_msg = strat_spec.is_compatible(inst)
        if not compat:
            checks.append(
                PreflightCheck("strategy_compatibility", False, incompat_msg or "Incompatible")
            )

    if require_live:
        checks.append(
            PreflightCheck(
                "global_live_flag",
                settings.live_trading_enabled,
                "SCALPER_LIVE_TRADING_ENABLED=true"
                if settings.live_trading_enabled
                else (
                    "Live trading is disabled in server configuration "
                    "(SCALPER_LIVE_TRADING_ENABLED=false)"
                ),
            )
        )
        approved_syms = {s.upper().strip() for s in settings.live_approved_symbols}
        inst_live_ok = (
            bot.symbol.upper() in approved_syms
            or f"{bot.exchange}:{bot.symbol}".upper() in approved_syms
        )
        checks.append(
            PreflightCheck(
                "instrument_live_approved",
                inst_live_ok,
                f"{bot.symbol} approved for live execution"
                if inst_live_ok
                else (
                    f"{bot.symbol} has not yet been independently validated for live execution "
                    "(Paper and Sandbox modes only)"
                ),
            )
        )
        if require_confirmation:
            confirmed = bot.live_confirmed_at is not None
            checks.append(
                PreflightCheck(
                    "user_confirmation",
                    confirmed,
                    f"Confirmed at {bot.live_confirmed_at.isoformat()}"
                    if bot.live_confirmed_at is not None
                    else (
                        "Explicit live-trading risk confirmation has not been recorded for this bot"
                    ),
                )
            )

    # 2. Kill switch check
    ks_state = await ks.kill_switch_state(db, bot.user_id, bot.id)
    checks.append(
        PreflightCheck(
            "kill_switch",
            not ks_state.active,
            "No active kill switches"
            if not ks_state.active
            else f"Kill switch active ({', '.join(ks_state.scopes)}): {ks_state.reason}",
        )
    )

    # 3. Unresolved orders check
    unresolved = int(
        (
            await db.execute(
                select(func.count(Order.id)).where(
                    Order.bot_id == bot.id,
                    Order.state.in_(list(UNRESOLVED_STATES)),
                )
            )
        ).scalar_one()
    )
    checks.append(
        PreflightCheck(
            "unresolved_orders",
            unresolved == 0,
            "0 unresolved orders"
            if unresolved == 0
            else f"{unresolved} unresolved order(s) must reconcile before starting",
        )
    )

    # 4. Risk configuration sanity
    cfg = await db.get(BotConfig, bot.active_config_id) if bot.active_config_id else None
    if cfg is None:
        checks.append(PreflightCheck("risk_config", False, "Bot has no active BotConfig"))
    else:
        sane = (
            cfg.max_daily_loss_quote > 0
            and Decimal(0) < cfg.max_drawdown_pct <= Decimal("25")
            and Decimal(0) < cfg.capital_per_trade_pct <= Decimal("50")
            and cfg.stop_loss_pct > 0
        )
        msg = (
            "Risk configuration within live guardrails"
            if sane
            else (
                "Risk limits exceed live guardrails "
                "(require max_drawdown_pct <= 25% and capital_per_trade_pct <= 50%)"
            )
        )
        checks.append(PreflightCheck("risk_config", sane, msg))
        if cfg.use_ai_filter:
            active_mv = (
                await db.execute(
                    select(ModelVersion).where(
                        ModelVersion.name == settings.ml_default_model_name,
                        ModelVersion.status == ModelStatus.ACTIVE,
                    )
                )
            ).scalar_one_or_none()
            if active_mv is None:
                checks.append(
                    PreflightCheck(
                        "ai_model_ready",
                        False,
                        "use_ai_filter=true requires an active promoted ML model",
                    )
                )
            else:
                mv_interval = str((active_mv.label_spec or {}).get("candle_interval", "1m"))
                aligned = mv_interval == cfg.candle_interval
                checks.append(
                    PreflightCheck(
                        "ai_model_ready",
                        aligned,
                        (
                            f"Active model {active_mv.name} v{active_mv.version} "
                            f"({mv_interval}) aligned"
                        )
                        if aligned
                        else (
                            f"Active model v{active_mv.version} trained on {mv_interval} candles "
                            f"does not match bot candle_interval={cfg.candle_interval}"
                        ),
                    )
                )

    # 5. Exchange account + decryption
    if bot.exchange_account_id is None:
        checks.append(
            PreflightCheck(
                "exchange_account",
                False,
                "No exchange_account_id linked to this bot",
            )
        )
        return PreflightReport(
            target_mode=target_mode,
            ready=False,
            checks=tuple(checks),
            fee_tier=None,
            product_rules=None,
            available_quote=None,
            available_base=None,
            checked_at=now,
        )

    try:
        acct, api_key, api_secret = await decrypt_account_credentials(
            db, keyring, account_id=bot.exchange_account_id, user_id=bot.user_id
        )
        checks.append(PreflightCheck("exchange_account", True, f"Account '{acct.label}' active"))
    except AppError as err:
        checks.append(PreflightCheck("exchange_account", False, err.message))
        return PreflightReport(
            target_mode=target_mode,
            ready=False,
            checks=tuple(checks),
            fee_tier=None,
            product_rules=None,
            available_quote=None,
            available_base=None,
            checked_at=now,
        )

    # 6. Live exchange checks: key_permissions, product_rules, balances, fee_tier
    rules: ProductRules | None = None
    fee_tier: FeeTier | None = None
    avail_quote: Decimal | None = None
    avail_base: Decimal | None = None

    catalog = catalog_factory(acct.exchange, acct.environment)
    try:
        rules = await catalog.fetch_product_rules(bot.symbol)
        tradable = rules.trading_enabled and not rules.cancel_only
        checks.append(
            PreflightCheck(
                "product_status",
                tradable,
                f"{rules.exchange_symbol} is {rules.status}"
                if tradable
                else (
                    f"{rules.exchange_symbol} is not tradable "
                    f"(status={rules.status}, cancel_only={rules.cancel_only})"
                ),
            )
        )
    except ExchangeError as exc:
        checks.append(PreflightCheck("product_status", False, f"Product lookup failed: {exc}"))
    finally:
        await catalog.close()

    adapter = account_factory(acct.exchange, acct.environment, api_key, api_secret)
    del api_key, api_secret
    try:
        try:
            perms = await adapter.fetch_key_permissions()
            assessment = assess_permissions(perms)
            acct.last_validated_at = now
            acct.transfer_enabled = perms.can_transfer
            if not assessment.ok:
                acct.status = ExchangeAccountStatus.INVALID
                acct.last_error = " ".join(assessment.errors)[:512]
                await db.commit()
                checks.append(PreflightCheck("key_permissions", False, " ".join(assessment.errors)))
            else:
                checks.append(
                    PreflightCheck(
                        "key_permissions",
                        True,
                        "Verified View + Trade enabled and Transfer/Withdraw disabled",
                    )
                )
        except ExchangeError as exc:
            checks.append(
                PreflightCheck("key_permissions", False, f"Permission check failed: {exc}")
            )

        try:
            balances = await adapter.fetch_balances()
            by_asset = {b.asset.upper(): b for b in balances}
            q_asset = rules.quote_asset.upper() if rules else "USD"
            b_asset = rules.base_asset.upper() if rules else "BTC"
            q_bal = by_asset.get(q_asset)
            b_bal = by_asset.get(b_asset)
            avail_quote = q_bal.available if q_bal is not None else Decimal(0)
            avail_base = b_bal.available if b_bal is not None else Decimal(0)

            await upsert_balance_snapshots(
                db,
                exchange_account_id=acct.id,
                fetched_at=now,
                balances=[
                    (
                        name,
                        item.available if item else Decimal(0),
                        item.hold if item else Decimal(0),
                    )
                    for name, item in ((q_asset, q_bal), (b_asset, b_bal))
                ],
            )

            min_quote = max(rules.quote_min_size if rules else Decimal(1), MIN_PREFLIGHT_QUOTE_USD)
            enough = avail_quote >= min_quote
            checks.append(
                PreflightCheck(
                    "account_balance",
                    enough,
                    f"Available {q_asset}: {plain(avail_quote)} (>= {plain(min_quote)})"
                    if enough
                    else (
                        f"Available {q_asset} ({plain(avail_quote)}) is below "
                        f"minimum required ({plain(min_quote)})"
                    ),
                )
            )
        except ExchangeError as exc:
            checks.append(PreflightCheck("account_balance", False, f"Balance check failed: {exc}"))

        try:
            fee_tier = await adapter.fetch_fee_tier()
            acct.fee_tier = fee_tier.as_json()
        except ExchangeError:
            fee_tier = None

        if cfg is not None and fee_tier is not None and strat_spec is not None:
            eff_raw = strat_spec.effective_raw_params(cfg.strategy_params, symbol=bot.symbol)
            params: Any = strat_spec.params_model.model_validate(eff_raw)
            stop_mode = getattr(params, "stop_mode", "pct")
            if stop_mode == "pct":
                fees = FeeModel(fee_tier.maker_rate, fee_tier.taker_rate)
                entry_liq = (
                    Liquidity.MAKER
                    if getattr(params, "entry_liquidity", "taker") == "maker"
                    else Liquidity.TAKER
                )
                rt = round_trip_cost(
                    fees,
                    spread_bps=Decimal("1"),
                    slippage_bps=Decimal("2"),
                    entry=entry_liq,
                    exit_=Liquidity.TAKER,
                )
                edge_mult = Decimal(str(getattr(params, "min_edge_multiple", 1.5)))
                required_tp_pct = rt.total * Decimal(100) * edge_mult
                required_disp = required_tp_pct.quantize(Decimal("0.01"))
                viable = cfg.take_profit_pct >= required_tp_pct
                tier_label = fee_tier.tier_name or "exchange fee tier"
                checks.append(
                    PreflightCheck(
                        "fee_edge_viability",
                        viable,
                        (
                            f"TP {plain(cfg.take_profit_pct)}% >= required {plain(required_disp)}% "
                            f"({plain(edge_mult)}x round-trip cost on {tier_label})"
                        )
                        if viable
                        else (
                            f"TP {plain(cfg.take_profit_pct)}% is below minimum viable "
                            f"{plain(required_disp)}% ({plain(edge_mult)}x round-trip "
                            f"cost on {tier_label}); cost gate would block 100% of entries"
                        ),
                    )
                )

        await db.commit()
    finally:
        await adapter.close()

    ready = all(c.passed for c in checks)
    return PreflightReport(
        target_mode=target_mode,
        ready=ready,
        checks=tuple(checks),
        fee_tier=fee_tier,
        product_rules=rules,
        available_quote=avail_quote,
        available_base=avail_base,
        checked_at=now,
    )
