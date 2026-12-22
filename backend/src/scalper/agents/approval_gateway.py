"""3-Mode Trade Approval Gateway (Analysis Only, Paper Trading, Controlled Live Execution).

Safety invariants:
1. Mode A (``analysis_only``) proposals can NEVER be approved into orders.
2. Every ``approve`` request re-checks decision expiration, fetches a fresh market quote,
   verifies price drift within configured tolerances, and re-runs the deterministic
   ``AgentTradeRiskValidator`` immediately prior to order submission.
3. Paper approvals execute through the existing write-ahead ``OrderManager`` + ``PaperExchange``
   + ``PaperWallet`` ledger (no duplicate trading engines).
4. Live approvals are disabled by default unless ``SCALPER_LIVE_TRADING_ENABLED=true``, a valid
   active ``ExchangeAccount`` is connected, and all deterministic risk checks pass.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.accounting.fees import FeeModel
from scalper.agents.context_builder import MarketContextBuilder
from scalper.agents.risk_validator import (
    AgentRiskAssessment,
    AgentTradeRiskValidator,
    GoldAgentRiskProfile,
    _floor_to_step,
    resolve_product_rules,
)
from scalper.ai_providers.schemas import DecisionAction, TradeDecisionOutput
from scalper.core.audit import record_audit
from scalper.core.ids import uuid7
from scalper.db.models import Bot, BotConfig, ExchangeAccount, Strategy
from scalper.db.models.ai_agents import AIAgent, AITradeDecision
from scalper.db.models.identity import User
from scalper.domain.enums import (
    BotStatus,
    ExchangeAccountStatus,
    ExitReason,
    OrderEventSource,
    OrderType,
    Side,
    TimeInForce,
    TradingMode,
)
from scalper.exchanges.alpaca.client import load_alpaca_credentials
from scalper.exchanges.alpaca.execution import AlpacaExecutionAdapter
from scalper.exchanges.base import ExecutionAdapter
from scalper.exchanges.coinbase.auth import load_signer
from scalper.exchanges.coinbase.execution import CoinbaseExecutionAdapter
from scalper.exchanges.mt5.client import load_mt5_credentials
from scalper.exchanges.mt5.execution import Mt5ExecutionAdapter
from scalper.execution.order_manager import OrderManager, OrderSubmission
from scalper.execution.preflight import decrypt_account_credentials
from scalper.marketdata.models import BookLevel, BookSide
from scalper.marketdata.orderbook import OrderBook
from scalper.paper.exchange import PaperExchange, PaperSlippageConfig
from scalper.paper.session import PaperWallet, ensure_paper_session, persist_wallet
from scalper.risk.models import IntentPurpose
from scalper.security.crypto import KeyRing


@dataclass(frozen=True, slots=True)
class ApprovalExecutionResult:
    decision: AITradeDecision
    risk_assessment: AgentRiskAssessment
    order_id: str | None = None
    order_state: str | None = None


class ApprovalGatewayError(ValueError):
    """Raised when a trade decision cannot be approved due to expiry, drift, or risk rejection."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class TradeApprovalGateway:
    """Validates, approves, rejects, or cancels structured ``AITradeDecision`` proposals."""

    def __init__(
        self,
        db: AsyncSession,
        keyring: KeyRing,
        *,
        live_trading_enabled: bool = False,
    ) -> None:
        self.db = db
        self.keyring = keyring
        self.live_trading_enabled = live_trading_enabled
        self.context_builder = MarketContextBuilder(db)
        self.risk_validator = AgentTradeRiskValidator(db)

    async def list_decisions(
        self,
        user: User,
        *,
        domain: str | None = None,
        approval_status: str | None = None,
        limit: int = 50,
    ) -> list[AITradeDecision]:
        stmt = (
            select(AITradeDecision)
            .where(AITradeDecision.user_id == user.id)
            .order_by(desc(AITradeDecision.created_at))
            .limit(limit)
        )
        if domain:
            stmt = stmt.where(AITradeDecision.domain == domain)
        if approval_status:
            stmt = stmt.where(AITradeDecision.approval_status == approval_status)
        return list((await self.db.execute(stmt)).scalars())

    async def get_decision(self, user: User, decision_id: uuid.UUID) -> AITradeDecision:
        row = (
            await self.db.execute(
                select(AITradeDecision).where(
                    AITradeDecision.id == decision_id,
                    AITradeDecision.user_id == user.id,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise LookupError("AI trade decision not found")
        return row

    async def _load_profile_for_decision(
        self, user: User, row: AITradeDecision
    ) -> GoldAgentRiskProfile:
        risk_cfg: dict[str, Any] = {}
        if row.agent_id is not None:
            agent = await self.db.get(AIAgent, row.agent_id)
            if agent is not None and agent.user_id == user.id:
                risk_cfg = dict(agent.risk_config or {})
        return self.risk_validator.build_effective_profile(user, risk_cfg)

    async def revalidate_decision(
        self,
        user: User,
        decision_id: uuid.UUID,
        *,
        now: datetime | None = None,
    ) -> tuple[AITradeDecision, AgentRiskAssessment]:
        ref_now = (now or datetime.now(UTC)).astimezone(UTC)
        row = await self.get_decision(user, decision_id)
        if row.domain == "options":
            expired = ref_now >= row.expires_at.astimezone(UTC)
            reasons = ["decision_expired"] if expired else []
            if not row.risk_approved:
                reasons.extend(row.risk_assessment.get("rejection_reasons") or ["risk_rejected"])
            assess = AgentRiskAssessment(
                approved=(not expired and row.risk_approved),
                actionable=row.decision in {"BUY_CALL", "BUY_PUT", "CLOSE_POSITION"},
                rejection_reasons=reasons,
                position_size=row.quantity or Decimal(0),
            )
            return row, assess

        parsed = TradeDecisionOutput.model_validate(row.decision_payload)
        profile = await self._load_profile_for_decision(user, row)
        candles = await self.context_builder.load_candles_for_timeframe(
            symbol=row.symbol, timeframe=row.timeframe, limit=5, as_of=ref_now
        )
        quote = await self.context_builder.load_latest_quote(
            symbol=row.symbol,
            latest_candle=candles[-1] if candles else None,
            now=ref_now,
        )
        assess = await self.risk_validator.validate_spot_or_gold_decision(
            user,
            parsed,
            quote=quote,
            profile=profile,
            operating_mode=row.operating_mode,
            exclude_decision_id=row.id,
            now=ref_now,
        )
        row.risk_assessment = assess.model_dump(mode="json")
        row.risk_approved = assess.approved
        if assess.position_size > 0:
            row.quantity = assess.position_size
        await self.db.flush()
        return row, assess

    async def reject_decision(
        self,
        user: User,
        decision_id: uuid.UUID,
        *,
        reason: str = "rejected by user",
        status_label: str = "rejected",
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> AITradeDecision:
        row = await self.get_decision(user, decision_id)
        if row.approval_status not in {"pending", "analysis_only"}:
            raise ApprovalGatewayError(
                "decision_not_pending",
                f"Decision is in terminal state {row.approval_status!r} and cannot be rejected.",
            )
        row.approval_status = status_label
        row.rejection_reason = reason.strip()[:512]
        row.decided_by_user_at = datetime.now(UTC)
        record_audit(
            self.db,
            action=f"ai_trade_decision_{status_label}",
            user_id=user.id,
            entity_type="ai_trade_decision",
            entity_id=row.id,
            ip_address=ip_address,
            request_id=request_id,
            details={"symbol": row.symbol, "reason": row.rejection_reason},
        )
        await self.db.flush()
        return row

    async def _ensure_or_create_execution_bot(
        self,
        user: User,
        *,
        symbol: str,
        exchange: str,
        mode: TradingMode,
        exchange_account_id: uuid.UUID | None,
    ) -> Bot:
        bot_name = f"AI Studio {mode.value.title()} ({symbol})"
        existing = (
            (
                await self.db.execute(
                    select(Bot).where(
                        Bot.user_id == user.id,
                        Bot.symbol == symbol,
                        Bot.exchange == exchange,
                        Bot.mode == mode,
                    )
                )
            )
            .scalars()
            .first()
        )
        if existing is not None:
            return existing

        preferred_code = "gold_intraday" if symbol == "XAU/USD" else "ema_scalper"
        strat = (
            await self.db.execute(select(Strategy).where(Strategy.code == preferred_code).limit(1))
        ).scalar_one_or_none()
        if strat is None:
            strat = (await self.db.execute(select(Strategy).limit(1))).scalar_one_or_none()
        if strat is None:
            strat = Strategy(
                id=uuid7(),
                code=preferred_code,
                version=1,
                name="AI Studio Managed Strategy",
                description="Auto-seeded strategy binding for AI Studio execution gateway.",
                params_schema={},
                is_enabled=True,
            )
            self.db.add(strat)
            await self.db.flush()

        now = datetime.now(UTC)
        bot = Bot(
            user_id=user.id,
            exchange_account_id=exchange_account_id,
            strategy_id=strat.id,
            name=bot_name[:100],
            exchange=exchange,
            symbol=symbol,
            mode=mode,
            status=BotStatus.STOPPED,
            live_confirmed_at=(now if mode is TradingMode.LIVE else None),
        )
        self.db.add(bot)
        await self.db.flush()

        cfg = BotConfig(
            bot_id=bot.id,
            version=1,
            created_by=user.id,
            candle_interval="5m",
            strategy_params={},
            capital_per_trade_pct=Decimal("2.0"),
            max_position_quote=Decimal("15000"),
            max_open_positions=1,
            take_profit_pct=Decimal("0.6"),
            stop_loss_pct=Decimal("0.3"),
            max_daily_loss_quote=Decimal("250"),
            max_drawdown_pct=Decimal("8.0"),
            max_spread_bps=Decimal("25"),
            max_slippage_bps=Decimal("10"),
            min_ai_confidence=Decimal("0.60"),
            use_ai_filter=True,
            max_trades_per_day=10,
            loss_streak_cooldown_n=3,
            cooldown_minutes=15,
            max_hold_minutes=120,
        )
        self.db.add(cfg)
        await self.db.flush()
        bot.active_config_id = cfg.id
        await self.db.flush()
        return bot

    async def approve_decision(
        self,
        user: User,
        decision_id: uuid.UUID,
        *,
        now: datetime | None = None,
        live_exec_override: ExecutionAdapter | None = None,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> ApprovalExecutionResult:
        """Revalidate freshness/drift/risk and execute approved Paper or Controlled Live order."""
        ref_now = (now or datetime.now(UTC)).astimezone(UTC)
        row = await self.get_decision(user, decision_id)

        if row.operating_mode == "analysis_only" or row.approval_status == "analysis_only":
            raise ApprovalGatewayError(
                "analysis_only_mode",
                "Mode A (Analysis Only) proposals never submit orders. Switch the agent to "
                "Paper Trading mode to simulate executions.",
            )
        if row.approval_status != "pending":
            raise ApprovalGatewayError(
                "decision_not_pending",
                f"Decision cannot be approved from state {row.approval_status!r}.",
            )
        if ref_now >= row.expires_at.astimezone(UTC):
            row.approval_status = "expired"
            row.rejection_reason = "Approval window expired prior to submission"
            row.decided_by_user_at = ref_now
            await self.db.flush()
            raise ApprovalGatewayError(
                "decision_expired",
                "Trade proposal expired before submission and was rejected for safety.",
            )

        if row.domain == "options":
            raise ApprovalGatewayError(
                "use_options_oms",
                "Options decisions execute through the dedicated Options Order Manager.",
            )

        parsed = TradeDecisionOutput.model_validate(row.decision_payload)
        profile = await self._load_profile_for_decision(user, row)
        candles = await self.context_builder.load_candles_for_timeframe(
            symbol=row.symbol, timeframe=row.timeframe, limit=5, as_of=ref_now
        )
        quote = await self.context_builder.load_latest_quote(
            symbol=row.symbol,
            latest_candle=candles[-1] if candles else None,
            now=ref_now,
        )
        assess = await self.risk_validator.validate_spot_or_gold_decision(
            user,
            parsed,
            quote=quote,
            profile=profile,
            operating_mode=row.operating_mode,
            exclude_decision_id=row.id,
            now=ref_now,
        )
        row.risk_assessment = assess.model_dump(mode="json")
        row.risk_approved = assess.approved
        row.decided_by_user_at = ref_now

        if not assess.approved or quote is None:
            joined = "; ".join(assess.rejection_reasons)[:512] or "revalidation_failed"
            row.approval_status = (
                "expired"
                if any(r.startswith("decision_expired") for r in assess.rejection_reasons)
                else "risk_rejected"
            )
            row.rejection_reason = joined
            await self.db.flush()
            raise ApprovalGatewayError(
                "revalidation_rejected", f"Pre-submit risk rejection: {joined}"
            )

        exchange = self.context_builder.resolve_exchange_for_symbol(row.symbol)
        rules = resolve_product_rules(row.symbol, exchange=exchange)
        is_exit = parsed.decision in {DecisionAction.CLOSE_POSITION, DecisionAction.REDUCE_POSITION}
        side = Side.SELL if (is_exit or parsed.decision is DecisionAction.SELL) else Side.BUY
        purpose = IntentPurpose.EXIT if is_exit else IntentPurpose.ENTRY
        order_type = (
            OrderType.MARKET
            if (is_exit or (parsed.entry is not None and parsed.entry.order_type == "MARKET"))
            else OrderType.LIMIT
        )
        # For paper fill simulation when LIMIT is marketable or at current ask, align limit price
        # or submit MARKET/LIMIT faithfully as requested by the proposal.
        limit_px = (
            parsed.entry.price
            if (order_type is OrderType.LIMIT and parsed.entry is not None)
            else None
        )
        expected_px = quote.bid if side is Side.SELL else quote.ask
        fee_rate = profile.commission_bps / Decimal("10000")
        fees = FeeModel(maker_rate=fee_rate, taker_rate=fee_rate)
        exec_qty = assess.position_size

        if row.operating_mode == "live":
            if not self.live_trading_enabled:
                row.approval_status = "risk_rejected"
                row.rejection_reason = "SCALPER_LIVE_TRADING_ENABLED=false"
                await self.db.flush()
                raise ApprovalGatewayError(
                    "live_trading_disabled",
                    "Live execution is disabled (SCALPER_LIVE_TRADING_ENABLED=false).",
                )
            acct = (
                (
                    await self.db.execute(
                        select(ExchangeAccount).where(
                            ExchangeAccount.user_id == user.id,
                            ExchangeAccount.exchange == exchange,
                            ExchangeAccount.status == ExchangeAccountStatus.ACTIVE,
                        )
                    )
                )
                .scalars()
                .first()
            )
            if acct is None:
                row.approval_status = "risk_rejected"
                row.rejection_reason = f"No active connected {exchange} broker account"
                await self.db.flush()
                raise ApprovalGatewayError(
                    "broker_not_connected",
                    f"Connect and validate an active {exchange} account before live approval.",
                )

            bot = await self._ensure_or_create_execution_bot(
                user,
                symbol=row.symbol,
                exchange=exchange,
                mode=TradingMode.LIVE,
                exchange_account_id=acct.id,
            )
            adapter: ExecutionAdapter
            if live_exec_override is not None:
                adapter = live_exec_override
            else:
                _, api_key, api_secret = await decrypt_account_credentials(
                    self.db, self.keyring, account_id=acct.id, user_id=user.id
                )
                if exchange == "mt5":
                    adapter = Mt5ExecutionAdapter(
                        acct.environment,
                        load_mt5_credentials(api_key, api_secret),
                        rules,
                        live_trading_enabled=True,
                    )
                elif exchange == "alpaca":
                    adapter = AlpacaExecutionAdapter(
                        acct.environment,
                        load_alpaca_credentials(api_key, api_secret),
                        rules,
                        live_trading_enabled=True,
                    )
                else:
                    adapter = CoinbaseExecutionAdapter(
                        acct.environment,
                        load_signer(api_key, api_secret),
                        rules,
                        live_trading_enabled=True,
                    )
                del api_key, api_secret

            om = OrderManager(adapter, rules, event_source=OrderEventSource.EXCHANGE_REST)
            try:
                res = await om.submit(
                    self.db,
                    OrderSubmission(
                        bot_id=bot.id,
                        mode=TradingMode.LIVE,
                        symbol=row.symbol,
                        side=side,
                        order_type=order_type,
                        quantity=assess.position_size,
                        expected_price=expected_px,
                        price=limit_px,
                        time_in_force=TimeInForce.GTC
                        if order_type is OrderType.LIMIT
                        else TimeInForce.IOC,
                        purpose=purpose,
                        strategy_code=parsed.strategy[:64],
                        exit_reason=ExitReason.SIGNAL if is_exit else None,
                        exchange_account_id=acct.id,
                        stop_price=parsed.stop_loss,
                        take_profit_price=parsed.take_profit,
                    ),
                )
            finally:
                if live_exec_override is None:
                    close_fn = getattr(adapter, "close", None)
                    if callable(close_fn):
                        await close_fn()
        else:
            bot = await self._ensure_or_create_execution_bot(
                user,
                symbol=row.symbol,
                exchange=exchange,
                mode=TradingMode.PAPER,
                exchange_account_id=None,
            )
            p_session = await ensure_paper_session(
                self.db,
                bot_id=bot.id,
                fees=fees,
                initial_quote=profile.starting_equity_usd,
                quote_asset=rules.quote_asset,
                base_asset=rules.base_asset,
            )
            wallet = PaperWallet.from_json(
                p_session.balances,
                quote_asset=rules.quote_asset,
                base_asset=rules.base_asset,
            )
            paper_slip_bps = Decimal("1")
            if side is Side.BUY:
                # Cap to what the paper wallet can actually afford at the slipped ask incl. fees.
                unit_cost = (
                    quote.ask
                    * (Decimal(1) + paper_slip_bps / Decimal("10000"))
                    * (Decimal(1) + fee_rate)
                )
                affordable = _floor_to_step(
                    wallet.avail(rules.quote_asset) / unit_cost, rules.base_increment
                )
                exec_qty = min(exec_qty, affordable)
                if exec_qty < rules.base_min_size:
                    row.approval_status = "risk_rejected"
                    row.rejection_reason = "insufficient_paper_balance"
                    await self.db.flush()
                    raise ApprovalGatewayError(
                        "insufficient_paper_balance",
                        "Paper wallet cannot afford the minimum lot at the current ask.",
                    )
            book = OrderBook(row.symbol)
            depth_qty = max(Decimal("1000"), exec_qty * Decimal(10))
            book.apply_snapshot(
                (
                    BookLevel(BookSide.BID, quote.bid, depth_qty),
                    BookLevel(BookSide.ASK, quote.ask, depth_qty),
                ),
                quote.ts,
            )
            paper_ex = PaperExchange(
                rules=rules,
                fees=fees,
                wallet=wallet,
                book_provider=lambda: book,
                slippage=PaperSlippageConfig(extra_slippage_bps=paper_slip_bps),
            )
            om = OrderManager(paper_ex, rules, event_source=OrderEventSource.PAPER)
            res = await om.submit(
                self.db,
                OrderSubmission(
                    bot_id=bot.id,
                    mode=TradingMode.PAPER,
                    symbol=row.symbol,
                    side=side,
                    order_type=order_type,
                    quantity=exec_qty,
                    expected_price=expected_px,
                    price=limit_px,
                    time_in_force=TimeInForce.GTC
                    if order_type is OrderType.LIMIT
                    else TimeInForce.IOC,
                    purpose=purpose,
                    strategy_code=parsed.strategy[:64],
                    exit_reason=ExitReason.SIGNAL if is_exit else None,
                    stop_price=parsed.stop_loss,
                    take_profit_price=parsed.take_profit,
                ),
            )
            await persist_wallet(self.db, p_session, wallet)

        # Refresh row after OrderManager internal commits
        row = await self.get_decision(user, decision_id)
        row.executed_order_id = str(res.order.id)
        row.quantity = exec_qty
        executed = res.order.filled_qty > 0 or res.order.state.value in {
            "filled",
            "accepted",
            "partially_filled",
        }
        row.approval_status = "executed" if executed else "execution_rejected"
        if row.approval_status == "execution_rejected":
            row.rejection_reason = res.order.state_reason or f"order_{res.order.state.value}"

        record_audit(
            self.db,
            action="ai_trade_decision_approved",
            user_id=user.id,
            entity_type="ai_trade_decision",
            entity_id=row.id,
            ip_address=ip_address,
            request_id=request_id,
            details={
                "symbol": row.symbol,
                "operating_mode": row.operating_mode,
                "order_id": str(res.order.id),
                "order_state": res.order.state.value,
                "quantity": str(exec_qty),
            },
        )
        await self.db.flush()
        return ApprovalExecutionResult(
            decision=row,
            risk_assessment=assess,
            order_id=str(res.order.id),
            order_state=res.order.state.value,
        )
