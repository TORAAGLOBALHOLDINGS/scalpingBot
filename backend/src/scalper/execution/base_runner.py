"""Shared base runner for ``PAPER``, ``SANDBOX``, and ``LIVE`` bot execution.

Consolidates strategy/feature synchronization, hot-reload warmup replay, stale maker-entry
TTL expiration, open-order cancellation, intratrade daily-loss / max-drawdown circuit
breakers, market-state snapshotting, and active ML predictor refresh.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import numpy as np
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.accounting.fees import FeeModel
from scalper.core.config import get_settings
from scalper.core.logging import get_logger
from scalper.core.money import quantize_db
from scalper.core.notifications import NotificationDispatcher, NotificationEvent
from scalper.db.models import (
    Bot,
    BotConfig,
    Order,
    Position,
    RiskEvent,
    Strategy,
    StudioRegisteredModel,
    Trade,
    User,
)
from scalper.domain.enums import (
    BotStatus,
    ExitReason,
    OrderState,
    OrderType,
    PositionStatus,
    RiskResult,
    Side,
    TradingMode,
)
from scalper.exchanges.base import ExchangeError, ProductRules
from scalper.exchanges.rules import round_limit_price
from scalper.execution.order_manager import OrderManager
from scalper.execution.state_machine import OPEN_STATES
from scalper.instruments.models import Instrument
from scalper.instruments.registry import get_instrument_registry
from scalper.marketdata import store
from scalper.marketdata.health import FeedHealth
from scalper.marketdata.orderbook import OrderBook
from scalper.ml.bundle import LoadedModel
from scalper.ml.features import FEATURE_NAMES
from scalper.ml.registry import load_active_model
from scalper.risk.engine import RiskEngine
from scalper.risk.models import AccountState, MarketState, RiskLimits
from scalper.strategies.base import ExitSignal, MarketContext
from scalper.strategies.base import Strategy as StrategyImpl
from scalper.strategies.ema_scalper import TradeSettings
from scalper.strategies.features import FeatureConfig
from scalper.strategies.registry import get_strategy
from scalper.studio.algorithms import StudioLoadedArtifact, deserialize_studio_artifact
from scalper.studio.feature_engineering import CATALOG_BY_NAME, OnlineStudioFeatureExtractor

log = get_logger("execution.base_runner")


class _StudioPredictorAdapter:
    """Adapts any 31-catalog-feature binary classification ``StudioLoadedArtifact`` online."""

    def __init__(
        self,
        artifact: StudioLoadedArtifact,
        *,
        name: str,
        version: int,
        model_version_id: uuid.UUID | None,
        extractor: OnlineStudioFeatureExtractor | None = None,
    ) -> None:
        self._artifact = artifact
        self._extractor = extractor
        self.name = name
        self.version = version
        self.algorithm = artifact.model_type
        self.feature_names = artifact.feature_names
        self.feature_set_hash = artifact.feature_hash
        self.model_version_id = model_version_id

    def predict_proba(self, features: Sequence[float]) -> Decimal:
        if tuple(self.feature_names) == FEATURE_NAMES and len(features) == len(FEATURE_NAMES):
            row = list(features)
        elif self._extractor is not None and self._extractor.last_feature_map is not None:
            fmap = self._extractor.last_feature_map
            row = [float(fmap[fname]) for fname in self.feature_names]
        elif len(features) == len(self.feature_names):
            row = list(features)
        else:
            raise ValueError(
                f"Studio predictor '{self.name}' requires {len(self.feature_names)} features; "
                "online Studio feature map is not warmed up."
            )
        arr = np.asarray([row], dtype=np.float64)
        prob = float(self._artifact.predict(arr)[0])
        prob = min(1.0, max(0.0, prob))
        return quantize_db(Decimal(f"{prob:.8f}"))


class BaseBotRunner:
    """Common state and risk/lifecycle primitives shared by paper, sandbox, and live runners."""

    def __init__(
        self,
        *,
        bot_id: uuid.UUID,
        user_id: uuid.UUID,
        symbol: str,
        mode: TradingMode,
        exchange_account_id: uuid.UUID | None,
        rules: ProductRules,
        book: OrderBook,
        health: FeedHealth,
        fees: FeeModel,
        orders: OrderManager,
        predictor: LoadedModel | None = None,
        exchange: str | None = None,
    ) -> None:
        self.bot_id = bot_id
        self.user_id = user_id
        self.symbol = symbol
        self.mode = mode
        self.exchange_account_id = exchange_account_id
        self.rules = rules
        self.book = book
        self.health = health
        self.fees = fees
        self.orders = orders
        self.risk = RiskEngine()
        self.strategy_code = "ema_scalper"
        self._config_id: uuid.UUID | None = None
        self._candle_interval = "1m"
        self._entry_liquidity = "taker"
        self._maker_entry_ttl_bars = 1
        self._breakeven_trigger_pct = Decimal(0)
        self._breakeven_offset_pct = Decimal("0.08")
        self._strategy: StrategyImpl | None = None
        self._extractor: OnlineStudioFeatureExtractor | None = None
        self._feature_cfg: FeatureConfig | None = None
        self._limits: RiskLimits | None = None
        self._last_ctx: MarketContext | None = None
        self._last_ml_vec: tuple[float, ...] | None = None
        self._predictor: Any = predictor
        self._pinned_predictor = predictor is not None
        self._studio_registered_model_id: uuid.UUID | None = None
        self._loaded_studio_sha: str | None = None
        self._notifier = NotificationDispatcher()
        resolved_ex = (exchange or "").strip().lower()
        if not resolved_ex:
            resolved_ex = (
                "mt5"
                if self.symbol.strip().upper() in {"XAU/USD", "XAUUSD"}
                else get_settings().md_exchange
            )
        self.venue_id = resolved_ex
        self.instrument: Instrument | None = get_instrument_registry().get_by_symbol(
            self.symbol, exchange=self.venue_id
        )
        try:
            from scalper.exchanges.registry import get_spec

            self.supports_post_only = get_spec(self.venue_id).capabilities.supports_post_only
        except LookupError:
            self.supports_post_only = True

    def resolve_post_only_maker_buy_price(self, planned_limit_px: Decimal | None) -> Decimal | None:
        """Re-peg a ``post_only`` maker BUY limit price against the latest in-memory L2 top-of-book
        immediately prior to order submission.

        Clamps to ``min(planned_limit_px, fresh_bid, fresh_ask - price_increment)`` so a 1-tick
        downward L2 micro-shift during pre-trade async DB awaits re-pegs passively below
        ``best_ask`` (avoiding ``post-only limit order would cross the order book`` rejections)
        while guaranteeing ``qty * final_limit_px <= qty * planned_limit_px``.
        """
        if planned_limit_px is None or planned_limit_px <= 0:
            return planned_limit_px
        fresh_top = self.book.top()
        if fresh_top is None:
            return planned_limit_px

        candidates: list[Decimal] = [planned_limit_px]
        if fresh_top.best_bid is not None and fresh_top.best_bid > 0:
            candidates.append(fresh_top.best_bid)
        if fresh_top.best_ask is not None and fresh_top.best_ask > self.rules.price_increment:
            candidates.append(fresh_top.best_ask - self.rules.price_increment)

        pegged = round_limit_price(min(candidates), Side.BUY, self.rules)
        return pegged if pegged > 0 else planned_limit_px

    async def _after_orders_canceled(self, db: AsyncSession, count: int) -> None:
        """Hook for subclasses (e.g. PaperBotRunner) to persist simulated wallet updates."""

    async def cancel_all_open_orders(
        self,
        db: AsyncSession,
        *,
        reason: str = "bot stopped",
        side: Side | None = None,
    ) -> int:
        stmt = select(Order).where(Order.bot_id == self.bot_id, Order.state.in_(list(OPEN_STATES)))
        if side is not None:
            stmt = stmt.where(Order.side == side)
        rows = list((await db.execute(stmt)).scalars())
        canceled = 0
        for ord_row in rows:
            try:
                await self.orders.cancel(
                    db, ord_row, strategy_code=self.strategy_code, reason=reason
                )
                canceled += 1
            except (TimeoutError, ExchangeError) as exc:
                log.warning(
                    "runner_cancel_order_failed",
                    bot_id=str(self.bot_id),
                    order_id=str(ord_row.id),
                    error=repr(exc),
                )
        if canceled:
            await self._after_orders_canceled(db, canceled)
        return canceled

    async def _expire_stale_entry_orders(self, db: AsyncSession, *, now: datetime) -> int:
        bar_delta = timedelta(minutes=5 if self._candle_interval == "5m" else 1)
        max_age = bar_delta * max(1, self._maker_entry_ttl_bars)
        open_buys = list(
            (
                await db.execute(
                    select(Order).where(
                        Order.bot_id == self.bot_id,
                        Order.side == Side.BUY,
                        Order.type == OrderType.LIMIT,
                        Order.state.in_([OrderState.ACCEPTED, OrderState.PARTIALLY_FILLED]),
                    )
                )
            ).scalars()
        )
        expired = 0
        for ord_row in open_buys:
            ref_ts = ord_row.accepted_at or ord_row.submitted_at or ord_row.created_at
            if ref_ts is not None and (now - ref_ts) >= max_age:
                try:
                    await self.orders.cancel(
                        db,
                        ord_row,
                        strategy_code=self.strategy_code,
                        reason=f"maker entry TTL expired ({self._maker_entry_ttl_bars} bars)",
                    )
                    expired += 1
                except (TimeoutError, ExchangeError) as exc:
                    log.warning(
                        "runner_expire_entry_cancel_failed",
                        bot_id=str(self.bot_id),
                        order_id=str(ord_row.id),
                        error=repr(exc),
                    )
        if expired:
            await self._after_orders_canceled(db, expired)
        return expired

    async def _check_intratrade_circuit_breaker(
        self,
        db: AsyncSession,
        *,
        bot: Bot | None,
        acc_state: AccountState,
        bid: Decimal,
    ) -> ExitSignal | None:
        assert self._limits is not None
        day_pnl = acc_state.realized_pnl_today + acc_state.unrealized_pnl
        dd = (
            (acc_state.peak_equity_quote - acc_state.equity_quote)
            / acc_state.peak_equity_quote
            * Decimal(100)
            if acc_state.peak_equity_quote > 0
            else Decimal(0)
        )
        check_name: str | None = None
        msg: str | None = None
        if day_pnl <= -self._limits.max_daily_loss_quote:
            check_name = "daily_loss"
            msg = f"intratrade day P&L {day_pnl} <= -{self._limits.max_daily_loss_quote}"
        elif dd >= self._limits.max_drawdown_pct:
            check_name = "max_drawdown"
            msg = f"intratrade drawdown {dd:.2f}% >= {self._limits.max_drawdown_pct}%"
        if check_name is None or msg is None:
            return None

        target_bot = bot or await db.get(Bot, self.bot_id)
        if target_bot is not None and target_bot.status is BotStatus.RUNNING:
            target_bot.status = BotStatus.HALTED
            target_bot.status_reason = msg[:255]
            db.add(
                RiskEvent(
                    bot_id=self.bot_id,
                    user_id=self.user_id,
                    check_name=check_name,
                    result=RiskResult.HALT,
                    message=msg[:512],
                    details={"day_pnl": str(day_pnl), "drawdown_pct": str(dd)},
                )
            )
            await db.flush()
            await self._notifier.notify_user(
                db,
                user_id=self.user_id,
                event=NotificationEvent(
                    event_type="bot_halted",
                    title=f"Bot '{target_bot.name}' halted by {check_name}",
                    message=msg,
                    bot_id=self.bot_id,
                    details={"check": check_name, "mode": self.mode.value},
                ),
            )
        return ExitSignal(self.symbol, ExitReason.MANUAL, bid, msg)

    async def _check_account_risk_profile(
        self,
        db: AsyncSession,
        *,
        proposed_notional_quote: Decimal,
        now: datetime,
    ) -> str | None:
        """Enforce cross-bot account-wide daily loss and exposure limits for ``self.user_id``."""
        user = await db.get(User, self.user_id)
        if user is None or not isinstance(user.preferences, dict):
            return None
        raw_rp = user.preferences.get("risk_profile")
        if not isinstance(raw_rp, dict):
            return None

        def _dec(key: str) -> Decimal | None:
            v = raw_rp.get(key)
            if v is None or v == "":
                return None
            try:
                d = Decimal(str(v))
                return d if d > 0 else None
            except (InvalidOperation, ValueError):
                return None

        max_daily_loss = _dec("max_daily_loss_quote")
        max_exposure = _dec("max_total_exposure_quote")
        if max_daily_loss is None and max_exposure is None:
            return None

        if max_daily_loss is not None:
            day_start = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
            realized_today = Decimal(
                (
                    await db.execute(
                        select(func.coalesce(func.sum(Trade.net_pnl), Decimal(0)))
                        .join(Bot, Bot.id == Trade.bot_id)
                        .where(
                            Bot.user_id == self.user_id,
                            Trade.mode == self.mode,
                            Trade.exit_time >= day_start,
                        )
                    )
                ).scalar_one()
            )
            if realized_today <= -max_daily_loss:
                return (
                    f"account daily loss {realized_today} <= -{max_daily_loss} "
                    f"across {self.mode.value} bots"
                )

        if max_exposure is not None:
            pos_exposure = Decimal(
                (
                    await db.execute(
                        select(func.coalesce(func.sum(Position.cost_basis_quote), Decimal(0)))
                        .join(Bot, Bot.id == Position.bot_id)
                        .where(
                            Bot.user_id == self.user_id,
                            Position.mode == self.mode,
                            Position.status != PositionStatus.CLOSED,
                        )
                    )
                ).scalar_one()
            )
            open_buy_orders = list(
                (
                    await db.execute(
                        select(Order)
                        .join(Bot, Bot.id == Order.bot_id)
                        .where(
                            Bot.user_id == self.user_id,
                            Order.mode == self.mode,
                            Order.side == Side.BUY,
                            Order.state.in_(list(OPEN_STATES)),
                        )
                    )
                ).scalars()
            )
            resting_buy_quote = sum(
                (
                    (o.price or o.expected_price or Decimal(0))
                    * max(Decimal(0), o.quantity - o.filled_qty)
                    for o in open_buy_orders
                ),
                Decimal(0),
            )
            total_after = pos_exposure + resting_buy_quote + proposed_notional_quote
            if total_after > max_exposure:
                return (
                    f"account total exposure {total_after:.2f} > {max_exposure:.2f} "
                    f"across {self.mode.value} bots"
                )
        return None

    def _maybe_ratchet_position_stop(self, pos: Position, current_bid: Decimal) -> bool:
        """Ratchet ``pos.stop_price`` to breakeven + fee offset once unrealized gain >= trigger."""
        if (
            self._breakeven_trigger_pct <= 0
            or pos.avg_entry_price is None
            or pos.avg_entry_price <= 0
            or current_bid <= 0
        ):
            return False
        hundred = Decimal(100)
        trigger_px = pos.avg_entry_price * (Decimal(1) + self._breakeven_trigger_pct / hundred)
        if current_bid < trigger_px:
            return False
        be_stop = quantize_db(
            pos.avg_entry_price * (Decimal(1) + self._breakeven_offset_pct / hundred)
        )
        # Never ratchet above current bid minus 1 tick so we do not self-trigger instantaneously
        if be_stop >= current_bid:
            return False
        if pos.stop_price is None or be_stop > pos.stop_price:
            pos.stop_price = be_stop
            return True
        return False

    async def _has_open_orders(self, db: AsyncSession, *, side: Side | None = None) -> bool:
        stmt = select(Order.id).where(
            Order.bot_id == self.bot_id, Order.state.in_(list(OPEN_STATES))
        )
        if side is not None:
            stmt = stmt.where(Order.side == side)
        row = (await db.execute(stmt.limit(1))).first()
        return row is not None

    def _build_market_state_with_depth(self, *, now: datetime, depth: int = 50) -> MarketState:
        snap = self.health.snapshot(now)
        atr_dec = (
            Decimal(str(self._last_ctx.atr_pct))
            if self._last_ctx is not None and self._last_ctx.atr_pct is not None
            else None
        )
        return MarketState(
            feed_live=bool(snap["live"]),
            book=self.book.top(),
            asks=self.book.asks(depth) if self.book.initialized else [],
            bids=self.book.bids(depth) if self.book.initialized else [],
            rules=self.rules,
            now=now,
            instrument=self.instrument,
            atr_pct=atr_dec,
        )

    async def _sync_strategy_and_extractor(
        self,
        db: AsyncSession,
        bot: Bot,
        *,
        expected_slippage_bps: Decimal,
        force: bool = False,
    ) -> None:
        if bot.active_config_id is None:
            raise ValueError(f"bot {bot.id} has no active_config_id")
        if not force and self._config_id == bot.active_config_id and self._strategy is not None:
            return
        cfg = await db.get(BotConfig, bot.active_config_id)
        if cfg is None:
            raise ValueError(f"BotConfig {bot.active_config_id} not found")
        strat_row = await db.get(Strategy, bot.strategy_id)
        self.strategy_code = strat_row.code if strat_row is not None else "ema_scalper"
        self.instrument = get_instrument_registry().get_by_symbol(bot.symbol, exchange=bot.exchange)

        spec = get_strategy(self.strategy_code)
        if self.instrument is not None:
            compat, incompat_reason = spec.is_compatible(self.instrument)
            if not compat:
                raise ValueError(incompat_reason or "Strategy incompatible with instrument")

        eff_raw = spec.effective_raw_params(cfg.strategy_params, symbol=bot.symbol)
        params: Any = spec.params_model.model_validate(eff_raw)
        trade_settings = TradeSettings(
            take_profit_pct=cfg.take_profit_pct,
            stop_loss_pct=cfg.stop_loss_pct,
            max_spread_bps=cfg.max_spread_bps,
            expected_slippage_bps=expected_slippage_bps,
            fees=self.fees,
            max_hold=(
                timedelta(minutes=cfg.max_hold_minutes)
                if cfg.max_hold_minutes is not None
                else None
            ),
            trading_hours=self.instrument.trading_hours if self.instrument is not None else None,
        )
        self._strategy = spec.create(cfg.strategy_params or {}, trade_settings, symbol=bot.symbol)
        feat_cfg = params.feature_config()
        need_rebuild = (
            self._extractor is None
            or self._candle_interval != cfg.candle_interval
            or self._feature_cfg != feat_cfg
        )
        prev_bars = self._extractor.bars if self._extractor is not None else 0
        if need_rebuild:
            self._extractor = OnlineStudioFeatureExtractor(self.symbol, feat_cfg)
            self._loaded_studio_sha = None
            if prev_bars > 0:
                recent = await store.latest_candles(
                    db,
                    self.venue_id,
                    self.symbol,
                    cfg.candle_interval,
                    max(260, self._extractor.warmup_bars + 40),
                )
                for c in recent:
                    self._last_ml_vec = self._extractor.step(c)
        raw_studio_mid = (cfg.strategy_params or {}).get("studio_registered_model_id")
        try:
            self._studio_registered_model_id = (
                uuid.UUID(str(raw_studio_mid)) if raw_studio_mid else None
            )
        except ValueError:
            self._studio_registered_model_id = None
        self._feature_cfg = feat_cfg
        self._candle_interval = cfg.candle_interval
        self._entry_liquidity = str(getattr(params, "entry_liquidity", "taker"))
        self._maker_entry_ttl_bars = int(getattr(params, "maker_entry_ttl_bars", 1))
        self._breakeven_trigger_pct = Decimal(
            str(getattr(params, "breakeven_trigger_pct", 0.0) or 0.0)
        )
        self._breakeven_offset_pct = Decimal(
            str(getattr(params, "breakeven_offset_pct", 0.08) or 0.0)
        )
        self._limits = RiskLimits.from_bot_config(cfg)
        self._config_id = cfg.id

    async def _refresh_predictor(self, db: AsyncSession) -> None:
        if self._pinned_predictor:
            return
        try:
            if self._studio_registered_model_id is not None:
                reg = await db.get(StudioRegisteredModel, self._studio_registered_model_id)
                if reg is not None and reg.task_type == "classification" and reg.artifact_uri:
                    if (
                        self._loaded_studio_sha == reg.artifact_sha256
                        and self._predictor is not None
                    ):
                        return
                    art_path = Path(reg.artifact_uri)
                    if await asyncio.to_thread(art_path.is_file):
                        raw_bytes = await asyncio.to_thread(art_path.read_bytes)
                        s_art = deserialize_studio_artifact(
                            raw_bytes, expected_sha256=reg.artifact_sha256
                        )
                        if s_art.feature_names and all(
                            f in CATALOG_BY_NAME for f in s_art.feature_names
                        ):
                            self._predictor = _StudioPredictorAdapter(
                                s_art,
                                name=reg.name,
                                version=reg.version,
                                model_version_id=reg.core_model_version_id,
                                extractor=self._extractor,
                            )
                            self._loaded_studio_sha = reg.artifact_sha256
                            return
            self._loaded_studio_sha = None
            default_model_name = get_settings().ml_default_model_name
            norm_sym = self.symbol.strip().upper().replace("-", "/")
            if default_model_name.lower().startswith("btc_") and not norm_sym.startswith("BTC/"):
                self._predictor = None
                return
            active = await load_active_model(db, default_model_name)
            self._predictor = active[1] if active is not None else None
        except Exception as exc:
            log.warning("runner_load_active_model_failed", mode=self.mode.value, error=repr(exc))
            self._predictor = None
