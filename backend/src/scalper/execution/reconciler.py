"""ExchangeReconciler: treats the exchange as the authoritative source of truth for
orders, fills, and balances.

Responsibilities:
1. Ingest real-time private ``user`` WebSocket order events, fetching exact ``OrderFill``
   records whenever cumulative quantity increases or an order closes.
2. Periodically reconcile all non-terminal orders (including ``UNKNOWN`` orders after network
   timeouts, respecting a grace window before declaring an absent order ``REJECTED``).
3. Fetch and snapshot exchange balances, and immediately ``HALT`` a live bot if the actual
   held base asset on the exchange falls below the ledger's open position quantity (e.g.
   manual liquidation on the exchange UI).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.core.logging import get_logger
from scalper.core.metrics import RECONCILIATION_RUNS
from scalper.core.money import quantize_db
from scalper.core.notifications import NotificationDispatcher, NotificationEvent
from scalper.db.models import (
    Bot,
    ExchangeBalanceSnapshot,
    Order,
    Position,
    RiskEvent,
)
from scalper.domain.enums import (
    BotStatus,
    OrderEventSource,
    PositionStatus,
    RiskResult,
    TradingMode,
)
from scalper.exchanges.base import (
    AccountAdapter,
    Balance,
    ExchangeOrderUpdate,
    ExchangeUnavailable,
    ProductRules,
)
from scalper.exchanges.coinbase.ws_user import UserOrderEvent
from scalper.execution.order_manager import OrderManager, OrderResult
from scalper.execution.state_machine import TERMINAL_STATES

log = get_logger("execution.reconciler")


@dataclass(frozen=True, slots=True)
class ExchangeBalanceView:
    available_quote: Decimal
    hold_quote: Decimal
    available_base: Decimal
    hold_base: Decimal
    fetched_at: datetime

    @property
    def total_quote(self) -> Decimal:
        return quantize_db(self.available_quote + self.hold_quote)

    @property
    def total_base(self) -> Decimal:
        return quantize_db(self.available_base + self.hold_base)

    def equity(self, mark_price: Decimal) -> Decimal:
        return quantize_db(self.total_quote + self.total_base * mark_price)


@dataclass(frozen=True, slots=True)
class ReconciliationReport:
    exchange_reachable: bool
    orders_checked: int
    balances: ExchangeBalanceView | None
    balance_drift_halted: bool
    drift_message: str | None = None


class ExchangeReconciler:
    def __init__(
        self,
        *,
        bot_id: uuid.UUID,
        user_id: uuid.UUID,
        exchange_account_id: uuid.UUID,
        rules: ProductRules,
        order_manager: OrderManager,
        account_adapter: AccountAdapter,
        unknown_grace: timedelta = timedelta(seconds=10),
        dust_tolerance: Decimal = Decimal("0.00000100"),
        mode: TradingMode = TradingMode.LIVE,
    ) -> None:
        self.bot_id = bot_id
        self.user_id = user_id
        self.exchange_account_id = exchange_account_id
        self.rules = rules
        self.order_manager = order_manager
        self.account_adapter = account_adapter
        self.unknown_grace = unknown_grace
        self.dust_tolerance = dust_tolerance
        self.mode = mode

    async def handle_user_ws_event(
        self,
        db: AsyncSession,
        ev: UserOrderEvent,
        *,
        strategy_code: str = "ema_scalper",
    ) -> OrderResult | None:
        """Apply a private ``user`` WS update to a tracked order."""
        order: Order | None = None
        if ev.client_order_id:
            order = (
                await db.execute(
                    select(Order).where(
                        Order.bot_id == self.bot_id,
                        Order.client_order_id == ev.client_order_id,
                    )
                )
            ).scalar_one_or_none()
        if order is None and ev.order_id:
            order = (
                await db.execute(
                    select(Order).where(
                        Order.bot_id == self.bot_id,
                        Order.exchange_order_id == ev.order_id,
                    )
                )
            ).scalar_one_or_none()
        if order is None:
            return None

        if ev.order_id and not order.exchange_order_id:
            order.exchange_order_id = ev.order_id

        # Whenever fills advanced or the order closed, query REST fills so positions update
        # exclusively from exact per-fill trade records.
        if ev.cumulative_qty > order.filled_qty or ev.state in TERMINAL_STATES:
            try:
                upd = await self.order_manager.adapter.get_order(
                    client_order_id=order.client_order_id,
                    exchange_order_id=ev.order_id or order.exchange_order_id,
                )
            except (TimeoutError, ExchangeUnavailable) as exc:
                log.warning(
                    "user_ws_fill_fetch_unavailable",
                    order_id=str(order.id),
                    error=repr(exc),
                )
                return None
            if upd is None:
                return None
            return await self.order_manager.apply_update(
                db,
                order,
                upd,
                strategy_code=strategy_code,
                source=OrderEventSource.EXCHANGE_WS,
            )

        if ev.state != order.state:
            ack_upd = ExchangeOrderUpdate(
                client_order_id=order.client_order_id,
                exchange_order_id=ev.order_id or order.exchange_order_id,
                state=ev.state,
                ts=ev.ts,
                reason=ev.reason,
                fills=(),
            )
            return await self.order_manager.apply_update(
                db,
                order,
                ack_upd,
                strategy_code=strategy_code,
                source=OrderEventSource.EXCHANGE_WS,
            )
        return None

    async def reconcile(
        self,
        db: AsyncSession,
        *,
        strategy_code: str = "ema_scalper",
        now: datetime | None = None,
    ) -> ReconciliationReport:
        current = now or datetime.now(UTC)
        order_results = await self.order_manager.reconcile_open_orders(
            db,
            bot_id=self.bot_id,
            strategy_code=strategy_code,
            unknown_grace=self.unknown_grace,
            now=current,
        )

        try:
            raw_balances = await self.account_adapter.fetch_balances()
        except (TimeoutError, ExchangeUnavailable) as exc:
            log.warning(
                "balance_reconcile_unavailable",
                bot_id=str(self.bot_id),
                error=repr(exc),
            )
            RECONCILIATION_RUNS.labels("false", "false").inc()
            return ReconciliationReport(
                exchange_reachable=False,
                orders_checked=len(order_results),
                balances=None,
                balance_drift_halted=False,
            )

        bal_view = await self._extract_and_snapshot_balances(db, raw_balances, current)
        halted, drift_msg = await self._check_base_position_drift(db, bal_view)
        await db.commit()
        RECONCILIATION_RUNS.labels("true", "true" if halted else "false").inc()
        return ReconciliationReport(
            exchange_reachable=True,
            orders_checked=len(order_results),
            balances=bal_view,
            balance_drift_halted=halted,
            drift_message=drift_msg,
        )

    async def _extract_and_snapshot_balances(
        self,
        db: AsyncSession,
        balances: list[Balance],
        fetched_at: datetime,
    ) -> ExchangeBalanceView:
        by_asset = {b.asset.upper(): b for b in balances}
        q = by_asset.get(self.rules.quote_asset.upper())
        b = by_asset.get(self.rules.base_asset.upper())

        for asset_name, item in (
            (self.rules.quote_asset.upper(), q),
            (self.rules.base_asset.upper(), b),
        ):
            avail = quantize_db(item.available if item is not None else Decimal(0))
            hold = quantize_db(item.hold if item is not None else Decimal(0))
            existing = (
                await db.execute(
                    select(ExchangeBalanceSnapshot).where(
                        ExchangeBalanceSnapshot.exchange_account_id == self.exchange_account_id,
                        ExchangeBalanceSnapshot.fetched_at == fetched_at,
                        ExchangeBalanceSnapshot.asset == asset_name,
                    )
                )
            ).scalar_one_or_none()
            if existing is not None:
                existing.available = avail
                existing.hold = hold
            else:
                db.add(
                    ExchangeBalanceSnapshot(
                        exchange_account_id=self.exchange_account_id,
                        fetched_at=fetched_at,
                        asset=asset_name,
                        available=avail,
                        hold=hold,
                    )
                )

        return ExchangeBalanceView(
            available_quote=q.available if q is not None else Decimal(0),
            hold_quote=q.hold if q is not None else Decimal(0),
            available_base=b.available if b is not None else Decimal(0),
            hold_base=b.hold if b is not None else Decimal(0),
            fetched_at=fetched_at,
        )

    async def _check_base_position_drift(
        self,
        db: AsyncSession,
        bal_view: ExchangeBalanceView,
    ) -> tuple[bool, str | None]:
        """Halt the live bot if exchange base balance cannot cover open LIVE position(s)."""
        expected_base = (
            await db.execute(
                select(func.coalesce(func.sum(Position.quantity), Decimal(0)))
                .join(Bot, Bot.id == Position.bot_id)
                .where(
                    Bot.exchange_account_id == self.exchange_account_id,
                    Position.mode == self.mode,
                    Position.symbol == self.rules.symbol,
                    Position.status != PositionStatus.CLOSED,
                )
            )
        ).scalar_one()
        expected_dec = Decimal(str(expected_base))
        if expected_dec <= 0:
            return False, None

        if bal_view.total_base + self.dust_tolerance >= expected_dec:
            return False, None

        msg = (
            f"exchange {self.rules.base_asset} balance ({bal_view.total_base}) is below "
            f"ledger open position ({expected_dec}); halting bot for manual reconciliation"
        )
        db.add(
            RiskEvent(
                bot_id=self.bot_id,
                user_id=self.user_id,
                check_name="balance_reconciliation",
                result=RiskResult.HALT,
                message=msg[:512],
                details={
                    "exchange_base_total": str(bal_view.total_base),
                    "ledger_open_base": str(expected_dec),
                },
            )
        )
        bot = await db.get(Bot, self.bot_id)
        if bot is not None and bot.mode is TradingMode.LIVE:
            bot.status = BotStatus.HALTED
            bot.status_reason = msg[:255]
        await NotificationDispatcher().notify_user(
            db,
            user_id=self.user_id,
            event=NotificationEvent(
                event_type="balance_drift_halt",
                title="Live bot halted due to Coinbase balance drift",
                message=msg,
                bot_id=self.bot_id,
                details={
                    "exchange_base_total": str(bal_view.total_base),
                    "ledger_open_base": str(expected_dec),
                },
            ),
        )
        log.error("live_balance_drift_halt", bot_id=str(self.bot_id), detail=msg)
        return True, msg
