"""Paper trading wallet and ``PaperSession`` persistence (HYPOTHETICAL balances only)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.accounting.fees import FeeModel
from scalper.core.money import plain, quantize_db, to_decimal
from scalper.db.models import PaperSession
from scalper.domain.enums import RunStatus

DEFAULT_PAPER_QUOTE_BALANCE = Decimal("10000")


@dataclass
class PaperWallet:
    """Exact Decimal balance & hold tracker for a hypothetical paper session."""

    quote_asset: str = "USD"
    base_asset: str = "BTC"
    available: dict[str, Decimal] = field(default_factory=dict)
    hold: dict[str, Decimal] = field(default_factory=dict)
    peak_equity: Decimal = Decimal(0)

    def __post_init__(self) -> None:
        self.available.setdefault(self.quote_asset, DEFAULT_PAPER_QUOTE_BALANCE)
        self.available.setdefault(self.base_asset, Decimal(0))
        self.hold.setdefault(self.quote_asset, Decimal(0))
        self.hold.setdefault(self.base_asset, Decimal(0))
        if self.peak_equity <= 0:
            self.peak_equity = self.total(self.quote_asset)

    def avail(self, asset: str) -> Decimal:
        return self.available.get(asset, Decimal(0))

    def held(self, asset: str) -> Decimal:
        return self.hold.get(asset, Decimal(0))

    def total(self, asset: str) -> Decimal:
        return quantize_db(self.avail(asset) + self.held(asset))

    def equity(
        self, mark_price: Decimal, *, contract_multiplier: Decimal = Decimal("1")
    ) -> Decimal:
        mult = contract_multiplier if contract_multiplier > 0 else Decimal("1")
        eq = quantize_db(
            self.total(self.quote_asset) + self.total(self.base_asset) * mark_price * mult
        )
        if eq > self.peak_equity:
            self.peak_equity = eq
        return eq

    def reserve(self, asset: str, amount: Decimal) -> None:
        amt = quantize_db(amount)
        if amt < 0:
            raise ValueError("reserve amount cannot be negative")
        if self.avail(asset) < amt:
            raise ValueError(f"insufficient {asset}: need {amt}, available {self.avail(asset)}")
        self.available[asset] = quantize_db(self.avail(asset) - amt)
        self.hold[asset] = quantize_db(self.held(asset) + amt)

    def release(self, asset: str, amount: Decimal) -> None:
        amt = min(quantize_db(amount), self.held(asset))
        if amt <= 0:
            return
        self.hold[asset] = quantize_db(self.held(asset) - amt)
        self.available[asset] = quantize_db(self.avail(asset) + amt)

    def settle_buy(
        self,
        *,
        base_qty: Decimal,
        quote_cost: Decimal,
        fee_quote: Decimal,
        from_hold: Decimal = Decimal(0),
    ) -> None:
        total_quote = quantize_db(quote_cost + fee_quote)
        if from_hold > 0:
            used_hold = min(quantize_db(from_hold), self.held(self.quote_asset))
            self.hold[self.quote_asset] = quantize_db(self.held(self.quote_asset) - used_hold)
            diff = quantize_db(used_hold - total_quote)
            if diff >= 0:
                # Refund unused hold (e.g. filled at better price or lower maker fee).
                self.available[self.quote_asset] = quantize_db(self.avail(self.quote_asset) + diff)
            else:
                needed = -diff
                if self.avail(self.quote_asset) < needed:
                    raise ValueError("insufficient quote balance to settle buy")
                self.available[self.quote_asset] = quantize_db(
                    self.avail(self.quote_asset) - needed
                )
        else:
            if self.avail(self.quote_asset) < total_quote:
                raise ValueError("insufficient quote balance to settle buy")
            self.available[self.quote_asset] = quantize_db(
                self.avail(self.quote_asset) - total_quote
            )
        self.available[self.base_asset] = quantize_db(self.avail(self.base_asset) + base_qty)

    def settle_sell(
        self,
        *,
        base_qty: Decimal,
        quote_proceeds: Decimal,
        fee_quote: Decimal,
        from_hold: bool = False,
    ) -> None:
        qty = quantize_db(base_qty)
        if from_hold:
            if self.held(self.base_asset) < qty:
                raise ValueError("insufficient held base balance to settle sell")
            self.hold[self.base_asset] = quantize_db(self.held(self.base_asset) - qty)
        else:
            if self.avail(self.base_asset) < qty:
                raise ValueError("insufficient available base balance to settle sell")
            self.available[self.base_asset] = quantize_db(self.avail(self.base_asset) - qty)
        net_quote = max(Decimal(0), quantize_db(quote_proceeds - fee_quote))
        self.available[self.quote_asset] = quantize_db(self.avail(self.quote_asset) + net_quote)

    def to_json(self) -> dict[str, Any]:
        return {
            self.quote_asset: plain(self.avail(self.quote_asset)),
            self.base_asset: plain(self.avail(self.base_asset)),
            "holds": {
                self.quote_asset: plain(self.held(self.quote_asset)),
                self.base_asset: plain(self.held(self.base_asset)),
            },
            "peak_equity": plain(self.peak_equity),
        }

    @classmethod
    def from_json(
        cls,
        data: dict[str, Any],
        *,
        quote_asset: str = "USD",
        base_asset: str = "BTC",
    ) -> PaperWallet:
        holds = data.get("holds") or {}
        avail = {
            quote_asset: to_decimal(str(data.get(quote_asset, DEFAULT_PAPER_QUOTE_BALANCE))),
            base_asset: to_decimal(str(data.get(base_asset, "0"))),
        }
        hold_map = {
            quote_asset: to_decimal(str(holds.get(quote_asset, "0"))),
            base_asset: to_decimal(str(holds.get(base_asset, "0"))),
        }
        peak_raw = data.get("peak_equity")
        peak = to_decimal(str(peak_raw)) if peak_raw is not None else Decimal(0)
        return cls(
            quote_asset=quote_asset,
            base_asset=base_asset,
            available=avail,
            hold=hold_map,
            peak_equity=peak,
        )


async def get_running_paper_session(db: AsyncSession, bot_id: uuid.UUID) -> PaperSession | None:
    res = await db.execute(
        select(PaperSession).where(
            PaperSession.bot_id == bot_id, PaperSession.status == RunStatus.RUNNING
        )
    )
    return res.scalar_one_or_none()


async def ensure_paper_session(
    db: AsyncSession,
    *,
    bot_id: uuid.UUID,
    fees: FeeModel,
    extra_slippage_bps: Decimal = Decimal("1"),
    initial_quote: Decimal = DEFAULT_PAPER_QUOTE_BALANCE,
    quote_asset: str = "USD",
    base_asset: str = "BTC",
) -> PaperSession:
    existing = await get_running_paper_session(db, bot_id)
    if existing is not None:
        return existing

    wallet = PaperWallet(
        quote_asset=quote_asset,
        base_asset=base_asset,
        available={quote_asset: quantize_db(initial_quote), base_asset: Decimal(0)},
    )
    starting = {quote_asset: plain(wallet.avail(quote_asset)), base_asset: "0"}
    session = PaperSession(
        bot_id=bot_id,
        status=RunStatus.RUNNING,
        started_at=datetime.now(UTC),
        starting_balances=starting,
        balances=wallet.to_json(),
        fee_model={
            "maker_rate": plain(fees.maker_rate),
            "taker_rate": plain(fees.taker_rate),
        },
        slippage_model={"extra_slippage_bps": plain(extra_slippage_bps), "mode": "l2_book_walk"},
        hypothetical=True,
    )
    db.add(session)
    await db.flush()
    return session


async def persist_wallet(db: AsyncSession, session: PaperSession, wallet: PaperWallet) -> None:
    session.balances = wallet.to_json()
    await db.flush()
