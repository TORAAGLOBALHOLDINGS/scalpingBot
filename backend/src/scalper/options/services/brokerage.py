"""Options brokerage account lifecycle: connect (validate + encrypt), list, select account,
balances (+ snapshot), positions, transactions, chain summary, revalidate, disconnect.

Broker-agnostic: everything broker-specific comes from ``BrokerSpec`` / ``BrokerAdapter``.
Plaintext credentials exist only transiently in memory and are never logged or returned.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.core.audit import record_audit
from scalper.core.errors import AppError
from scalper.core.ids import uuid7
from scalper.core.logging import get_logger
from scalper.db.models.identity import User
from scalper.options.brokers.base import (
    BrokerAccount,
    BrokerAdapter,
    BrokerAdapterFactory,
    BrokerAuthError,
    BrokerBalances,
    BrokerCredentials,
    BrokerError,
    BrokerPosition,
    BrokerRejected,
    BrokerTransaction,
    BrokerUnavailable,
    OptionChain,
)
from scalper.options.brokers.registry import UnsupportedBroker, get_broker_spec
from scalper.options.domain.enums import (
    OptionsAccountStatus,
    OptionsAccountType,
    OptionsEnvironment,
    OptionsOrderAction,
    OptionsTimeInForce,
    OptionsTradingMode,
)
from scalper.options.oms.reconciler import BrokerDryRunResult, BrokerOrderSnapshot
from scalper.options.persistence.models import (
    OptionsAccountSnapshot,
    OptionsBrokerageAccount,
    OptionsBrokerageCredential,
    OptionsStrategy,
)
from scalper.security.crypto import KeyRing

log = get_logger("options.brokerage")

F_CLIENT_ID = "client_id"
F_CLIENT_SECRET = "client_secret"  # noqa: S105 - field name
F_REFRESH = "refresh_token"


def _now() -> datetime:
    return datetime.now(UTC)


def _not_found() -> AppError:
    return AppError(404, "not_found", "Options brokerage account not found")


def map_broker_error(exc: BrokerError) -> AppError:
    if isinstance(exc, BrokerAuthError):
        return AppError(
            400,
            "broker_credentials_rejected",
            "The brokerage rejected these OAuth credentials or the refresh token has expired. "
            "Generate a new refresh token and reconnect.",
        )
    if isinstance(exc, BrokerUnavailable):
        if "Sandbox disabled" in str(exc):
            return AppError(
                503,
                "broker_unavailable",
                "The tastytrade sandbox API is temporarily disabled upstream (HTTP 503: "
                "Sandbox disabled). Try again after tastytrade cert maintenance or connect "
                "a read-only production market-data account.",
            )
        return AppError(503, "broker_unavailable", "The brokerage is unreachable. Try again later.")
    if isinstance(exc, BrokerRejected):
        return AppError(502, "broker_rejected", f"The brokerage refused the request: {exc}"[:300])
    return AppError(502, "broker_error", "Unexpected brokerage error")


def _accounts_json(accounts: list[BrokerAccount]) -> list[dict[str, object]]:
    return [
        {
            "account_number": a.account_number,
            "account_type": a.account_type.value if a.account_type else None,
            "nickname": a.nickname,
            "is_closed": a.is_closed,
            "options_level": a.options_level,
        }
        for a in accounts
    ]


@dataclass(frozen=True, slots=True)
class ConnectOutcome:
    account: OptionsBrokerageAccount
    key_hint: str
    warnings: list[str]


class OptionsBrokerageService:
    def __init__(
        self,
        db: AsyncSession,
        keyring: KeyRing,
        factory: BrokerAdapterFactory,
        *,
        ip: str | None = None,
        request_id: str | None = None,
    ) -> None:
        self.db = db
        self.keys = keyring
        self.factory = factory
        self.ip = ip
        self.request_id = request_id

    # ------------------------------------------------------------------ helpers
    def _audit(self, action: str, user: User, account_id: uuid.UUID, **details: object) -> None:
        record_audit(
            self.db,
            action=action,
            user_id=user.id,
            entity_type="options_brokerage_account",
            entity_id=account_id,
            ip_address=self.ip,
            request_id=self.request_id,
            details=dict(details),
        )

    async def _get(self, user: User, account_id: uuid.UUID) -> OptionsBrokerageAccount:
        acct = await self.db.get(OptionsBrokerageAccount, account_id)
        if acct is None or acct.user_id != user.id:
            raise _not_found()
        return acct

    async def _credential_row(self, acct: OptionsBrokerageAccount) -> OptionsBrokerageCredential:
        row = (
            await self.db.execute(
                select(OptionsBrokerageCredential).where(
                    OptionsBrokerageCredential.account_id == acct.id,
                    OptionsBrokerageCredential.revoked_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise AppError(409, "credentials_missing", "No active credentials for this account")
        return row

    def _decrypt(self, row: OptionsBrokerageCredential) -> BrokerCredentials:
        plain = self.keys.open_record(
            str(row.id),
            row.data_key_wrapped,
            row.master_key_version,
            {
                F_CLIENT_ID: row.client_id_ciphertext,
                F_CLIENT_SECRET: row.client_secret_ciphertext,
                F_REFRESH: row.refresh_token_ciphertext,
            },
        )
        return BrokerCredentials(plain[F_CLIENT_ID], plain[F_CLIENT_SECRET], plain[F_REFRESH])

    def _seal_into(self, row: OptionsBrokerageCredential, creds: BrokerCredentials) -> None:
        sealed = self.keys.seal_record(
            str(row.id),
            {
                F_CLIENT_ID: creds.client_id,
                F_CLIENT_SECRET: creds.client_secret,
                F_REFRESH: creds.refresh_token,
            },
        )
        row.client_id_ciphertext = sealed.fields[F_CLIENT_ID]
        row.client_secret_ciphertext = sealed.fields[F_CLIENT_SECRET]
        row.refresh_token_ciphertext = sealed.fields[F_REFRESH]
        row.data_key_wrapped = sealed.wrapped_data_key
        row.master_key_version = sealed.master_key_version
        row.key_hint = creds.hint()

    async def _persist_rotation(
        self, row: OptionsBrokerageCredential, creds: BrokerCredentials, adapter: BrokerAdapter
    ) -> None:
        rotated = adapter.rotated_refresh_token()
        if rotated and rotated != creds.refresh_token:
            self._seal_into(row, BrokerCredentials(creds.client_id, creds.client_secret, rotated))
            row.refresh_token_rotated_at = _now()
            log.info("options_refresh_token_rotated", account_id=str(row.account_id))

    @asynccontextmanager
    async def _adapter(self, acct: OptionsBrokerageAccount) -> AsyncIterator[BrokerAdapter]:
        row = await self._credential_row(acct)
        creds = self._decrypt(row)
        adapter = self.factory(acct.broker, acct.environment, creds)
        try:
            yield adapter
        except BrokerError as exc:
            if isinstance(exc, BrokerAuthError):
                acct.status = OptionsAccountStatus.INVALID
                acct.last_error = "brokerage rejected credentials / refresh token"
            raise map_broker_error(exc) from None
        finally:
            try:
                await self._persist_rotation(row, creds, adapter)
            finally:
                await adapter.close()
            del creds

    @staticmethod
    def _require_account_number(acct: OptionsBrokerageAccount) -> str:
        if not acct.broker_account_number:
            raise AppError(409, "account_not_selected", "Select a brokerage account number first.")
        return acct.broker_account_number

    # ------------------------------------------------------------------ connect
    async def connect(
        self,
        user: User,
        *,
        broker: str,
        environment: OptionsEnvironment,
        label: str,
        client_id: str,
        client_secret: str,
        refresh_token: str,
        account_number: str | None,
    ) -> ConnectOutcome:
        try:
            spec = get_broker_spec(broker)
        except UnsupportedBroker:
            raise AppError(
                400, "unsupported_broker", f"Unsupported options broker: {broker}"
            ) from None
        if environment not in spec.environments:
            raise AppError(400, "unsupported_environment", "Environment not supported")
        try:
            creds = spec.normalize_credentials(client_id, client_secret, refresh_token)
        except ValueError as exc:
            raise AppError(422, "invalid_credentials_format", str(exc)) from None

        existing = (
            await self.db.execute(
                select(OptionsBrokerageAccount).where(
                    OptionsBrokerageAccount.user_id == user.id,
                    OptionsBrokerageAccount.broker == broker,
                    OptionsBrokerageAccount.environment == environment,
                    OptionsBrokerageAccount.label == label,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            raise AppError(
                409, "account_exists", "A brokerage connection with this label already exists"
            )

        adapter = self.factory(broker, environment, creds)
        try:
            accounts = await adapter.list_accounts()
            rotated = adapter.rotated_refresh_token()
        except BrokerError as exc:
            raise map_broker_error(exc) from None
        finally:
            await adapter.close()
        if rotated:
            creds = BrokerCredentials(creds.client_id, creds.client_secret, rotated)

        open_accounts = [a for a in accounts if not a.is_closed]
        if not open_accounts:
            raise AppError(
                400, "no_brokerage_accounts", "No open brokerage accounts are linked to this login."
            )
        warnings: list[str] = []
        selected: BrokerAccount | None = None
        if account_number:
            wanted = account_number.strip().upper()
            selected = next((a for a in open_accounts if a.account_number == wanted), None)
            if selected is None:
                raise AppError(400, "account_not_found", "That account number is not available")
        elif len(open_accounts) == 1:
            selected = open_accounts[0]
        else:
            warnings.append(
                f"{len(open_accounts)} accounts found. Select which account the options "
                "module should use."
            )
        if selected is not None and selected.account_type is not None:
            if selected.account_type.value != "cash":
                warnings.append(
                    "This is a margin account. The options module still enforces cash-only, "
                    "long-premium trading (no margin borrowing, no short options)."
                )

        now = _now()
        acct = OptionsBrokerageAccount(
            id=uuid7(),
            user_id=user.id,
            broker=broker,
            environment=environment,
            label=label,
            status=OptionsAccountStatus.ACTIVE,
            broker_account_number=selected.account_number if selected else None,
            account_type=selected.account_type if selected else None,
            trading_mode=OptionsTradingMode.PAPER,
            live_enabled=False,
            available_accounts=_accounts_json(open_accounts),
            permissions={"options_level": selected.options_level if selected else None},
            last_validated_at=now,
        )
        self.db.add(acct)
        await self.db.flush()
        cred = OptionsBrokerageCredential(id=uuid7(), account_id=acct.id)
        self._seal_into(cred, creds)
        self.db.add(cred)
        self._audit(
            "options.broker.connect",
            user,
            acct.id,
            broker=broker,
            environment=environment.value,
            key_hint=creds.hint(),
            account_selected=bool(selected),
        )
        await self.db.commit()
        del creds
        log.info("options_broker_connected", account_id=str(acct.id), broker=broker)
        return ConnectOutcome(acct, cred.key_hint, warnings)

    # ------------------------------------------------------------------ queries
    async def list_accounts(self, user: User) -> list[tuple[OptionsBrokerageAccount, str | None]]:
        rows = (
            await self.db.execute(
                select(OptionsBrokerageAccount, OptionsBrokerageCredential.key_hint)
                .outerjoin(
                    OptionsBrokerageCredential,
                    (OptionsBrokerageCredential.account_id == OptionsBrokerageAccount.id)
                    & OptionsBrokerageCredential.revoked_at.is_(None),
                )
                .where(OptionsBrokerageAccount.user_id == user.id)
                .order_by(OptionsBrokerageAccount.created_at)
            )
        ).all()
        return [(a, h) for a, h in rows]

    async def get_account(self, user: User, account_id: uuid.UUID) -> OptionsBrokerageAccount:
        return await self._get(user, account_id)

    async def select_account(
        self, user: User, account_id: uuid.UUID, account_number: str
    ) -> OptionsBrokerageAccount:
        acct = await self._get(user, account_id)
        wanted = account_number.strip().upper()
        match = next(
            (a for a in acct.available_accounts if a.get("account_number") == wanted), None
        )
        if match is None:
            raise AppError(400, "account_not_found", "That account number is not available")
        acct.broker_account_number = wanted
        raw_type = match.get("account_type")
        acct.account_type = OptionsAccountType(raw_type) if raw_type else None
        self._audit("options.broker.select_account", user, acct.id)
        await self.db.commit()
        return acct

    async def revalidate(
        self, user: User, account_id: uuid.UUID
    ) -> tuple[OptionsBrokerageAccount, list[str]]:
        acct = await self._get(user, account_id)
        warnings: list[str] = []
        try:
            async with self._adapter(acct) as adapter:
                accounts = await adapter.list_accounts()
        except AppError:
            await self.db.commit()
            raise
        open_accounts = [a for a in accounts if not a.is_closed]
        acct.available_accounts = _accounts_json(open_accounts)
        if acct.broker_account_number and not any(
            a.account_number == acct.broker_account_number for a in open_accounts
        ):
            warnings.append("The selected account is no longer available at the brokerage.")
            acct.broker_account_number = None
        acct.status = OptionsAccountStatus.ACTIVE
        acct.last_error = None
        acct.last_validated_at = _now()
        self._audit("options.broker.revalidate", user, acct.id)
        await self.db.commit()
        return acct, warnings

    async def balances(self, user: User, account_id: uuid.UUID) -> BrokerBalances:
        acct = await self._get(user, account_id)
        number = self._require_account_number(acct)
        try:
            async with self._adapter(acct) as adapter:
                bal = await adapter.get_balances(number)
        except AppError:
            await self.db.commit()
            raise
        self.db.add(
            OptionsAccountSnapshot(
                account_id=acct.id,
                broker_account_number=number,
                cash_balance=bal.cash_balance,
                net_liquidating_value=bal.net_liquidating_value,
                derivative_buying_power=bal.derivative_buying_power,
                equity_buying_power=bal.equity_buying_power,
                cash_available_to_withdraw=bal.cash_available_to_withdraw,
                settled_cash_estimate=bal.settled_cash_estimate,
                raw=dict(bal.raw),
            )
        )
        await self.db.commit()
        return bal

    async def positions(self, user: User, account_id: uuid.UUID) -> list[BrokerPosition]:
        acct = await self._get(user, account_id)
        number = self._require_account_number(acct)
        async with self._adapter(acct) as adapter:
            out = await adapter.get_positions(number)
        await self.db.commit()
        return out

    async def transactions(
        self, user: User, account_id: uuid.UUID, *, days: int
    ) -> list[BrokerTransaction]:
        acct = await self._get(user, account_id)
        number = self._require_account_number(acct)
        end = datetime.now(UTC).date()
        start = end - timedelta(days=days)
        async with self._adapter(acct) as adapter:
            out = await adapter.get_transactions(number, start=start, end=end)
        await self.db.commit()
        return out

    async def option_chain(self, user: User, account_id: uuid.UUID, underlying: str) -> OptionChain:
        acct = await self._get(user, account_id)
        async with self._adapter(acct) as adapter:
            chain = await adapter.get_option_chain(underlying)
        await self.db.commit()
        return chain

    async def disconnect(self, user: User, account_id: uuid.UUID) -> None:
        acct = await self._get(user, account_id)
        if acct.live_enabled:
            raise AppError(
                409, "live_enabled", "Disable live trading for this account before disconnecting."
            )
        self._audit("options.broker.disconnect", user, acct.id, broker=acct.broker)
        await self.db.delete(acct)  # credentials cascade-delete
        await self.db.commit()

    # ------------------------------------------------- M9 Live Execution Gate
    LIVE_CONFIRMATION_PHRASE = "I AUTHORIZE LIVE OPTIONS ORDERS"

    async def enable_live_trading(
        self,
        user: User,
        account_id: uuid.UUID,
        *,
        confirmation_phrase: str,
        confirmed: bool,
        server_live_enabled: bool,
        override_paper_soak: bool = False,
        redis: Any = None,
    ) -> tuple[OptionsBrokerageAccount, str | None]:
        from scalper.options.services.config import OptionsConfigService
        from scalper.options.services.readiness import evaluate_options_live_readiness

        acct = await self._get(user, account_id)
        if not server_live_enabled:
            raise AppError(
                409,
                "server_options_live_disabled",
                "Server flag SCALPER_OPTIONS_LIVE_TRADING_ENABLED is false; live options "
                "execution is blocked at the server boundary.",
            )
        if not user.mfa_enabled:
            raise AppError(
                403,
                "mfa_required_for_live_options",
                "Multi-factor authentication (TOTP MFA) must be enabled before authorizing "
                "live options trading.",
            )
        if not confirmed or confirmation_phrase.strip() != self.LIVE_CONFIRMATION_PHRASE:
            raise AppError(
                400,
                "invalid_live_confirmation_phrase",
                f"Type the exact phrase '{self.LIVE_CONFIRMATION_PHRASE}' and confirm.",
            )
        if acct.status is not OptionsAccountStatus.ACTIVE or not acct.broker_account_number:
            raise AppError(
                409,
                "broker_account_not_ready",
                "Select and validate an active brokerage account number before enabling live mode.",
            )
        if acct.environment is not OptionsEnvironment.PRODUCTION:
            raise AppError(
                409,
                "sandbox_account_live_blocked",
                "Sandbox brokerage accounts cannot be promoted to live real-money mode. "
                "Connect and validate a production brokerage account.",
            )

        prof = await OptionsConfigService(self.db).get_default_profile(user)
        readiness = await evaluate_options_live_readiness(
            self.db,
            user,
            prof,
            server_live_enabled=server_live_enabled,
            redis=redis,
        )
        recon_gate = next((g for g in readiness.gates if g.name == "reconciliation_clean"), None)
        if recon_gate is not None and not recon_gate.passed:
            raise AppError(
                409,
                "reconciliation_not_clean",
                f"Resolve UNKNOWN orders and position discrepancies before enabling live mode "
                f"({recon_gate.current_value}).",
            )
        if not readiness.soak_ready and not override_paper_soak:
            unmet = "; ".join(
                f"{g.label} ({g.current_value}, need {g.required_value})"
                for g in readiness.gates
                if g.category == "paper_soak" and not g.passed
            )
            raise AppError(
                409,
                "paper_soak_incomplete",
                f"RTH Paper Soak requirements not yet met: {unmet}.",
            )

        now = datetime.now(UTC)
        acct.trading_mode = OptionsTradingMode.LIVE
        acct.live_enabled = True
        acct.live_enabled_at = now
        acct.live_enabled_by = user.id
        self._audit(
            "options.broker.enable_live",
            user,
            acct.id,
            broker=acct.broker,
            environment=acct.environment.value,
            account_number=acct.broker_account_number,
            paper_soak_ready=readiness.soak_ready,
            paper_soak_overridden=bool(override_paper_soak and not readiness.soak_ready),
        )
        await self.db.commit()
        await self.db.refresh(acct)
        cred = await self._credential_row(acct)
        return acct, cred.key_hint

    async def disable_live_trading(
        self, user: User, account_id: uuid.UUID
    ) -> tuple[OptionsBrokerageAccount, str | None]:
        acct = await self._get(user, account_id)
        acct.live_enabled = False
        acct.trading_mode = OptionsTradingMode.PAPER

        # Automatically disarm any live-enabled options strategies for this user
        live_strats = list(
            (
                await self.db.execute(
                    select(OptionsStrategy).where(
                        OptionsStrategy.user_id == user.id,
                        OptionsStrategy.enabled_live.is_(True),
                    )
                )
            ).scalars()
        )
        for st in live_strats:
            st.enabled_live = False

        self._audit(
            "options.broker.disable_live",
            user,
            acct.id,
            broker=acct.broker,
            disarmed_strategies=len(live_strats),
        )
        await self.db.commit()
        await self.db.refresh(acct)
        row = (
            await self.db.execute(
                select(OptionsBrokerageCredential).where(
                    OptionsBrokerageCredential.account_id == acct.id,
                    OptionsBrokerageCredential.revoked_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        return acct, (row.key_hint if row else None)

    def build_live_executor(self, user: User) -> BrokerageAccountOrderExecutor:
        return BrokerageAccountOrderExecutor(self, user)


class BrokerageAccountOrderExecutor:
    """Bridges ``OptionsOrderManager`` to the active ``BrokerAdapter`` order methods."""

    def __init__(self, service: OptionsBrokerageService, user: User) -> None:
        self._svc = service
        self._user = user

    async def _active_account(self, account_number: str) -> OptionsBrokerageAccount:
        acct = (
            await self._svc.db.execute(
                select(OptionsBrokerageAccount).where(
                    OptionsBrokerageAccount.user_id == self._user.id,
                    OptionsBrokerageAccount.broker_account_number == account_number,
                    OptionsBrokerageAccount.status == OptionsAccountStatus.ACTIVE,
                )
            )
        ).scalar_one_or_none()
        if acct is None:
            raise AppError(
                409, "broker_account_not_found", "Active options brokerage account missing."
            )
        return acct

    async def dry_run_order(
        self,
        account_number: str,
        *,
        occ_symbol: str,
        action: OptionsOrderAction,
        quantity: int,
        limit_price: Decimal,
        time_in_force: OptionsTimeInForce,
    ) -> BrokerDryRunResult:
        acct = await self._active_account(account_number)
        async with self._svc._adapter(acct) as adapter:
            fn: Any = getattr(adapter, "dry_run_order", None)
            if fn is None:
                raise BrokerError(f"{acct.broker} adapter does not implement dry_run_order")
            return await fn(  # type: ignore[no-any-return]
                account_number,
                occ_symbol=occ_symbol,
                action=action,
                quantity=quantity,
                limit_price=limit_price,
                time_in_force=time_in_force,
            )

    async def submit_order(
        self,
        account_number: str,
        *,
        client_order_id: str,
        occ_symbol: str,
        action: OptionsOrderAction,
        quantity: int,
        limit_price: Decimal,
        time_in_force: OptionsTimeInForce,
    ) -> BrokerOrderSnapshot:
        acct = await self._active_account(account_number)
        async with self._svc._adapter(acct) as adapter:
            fn: Any = getattr(adapter, "submit_order", None)
            if fn is None:
                raise BrokerError(f"{acct.broker} adapter does not implement submit_order")
            return await fn(  # type: ignore[no-any-return]
                account_number,
                client_order_id=client_order_id,
                occ_symbol=occ_symbol,
                action=action,
                quantity=quantity,
                limit_price=limit_price,
                time_in_force=time_in_force,
            )

    async def replace_order(
        self,
        account_number: str,
        broker_order_id: str,
        *,
        quantity: int,
        limit_price: Decimal,
        time_in_force: OptionsTimeInForce,
    ) -> BrokerOrderSnapshot:
        acct = await self._active_account(account_number)
        async with self._svc._adapter(acct) as adapter:
            fn: Any = getattr(adapter, "replace_order", None)
            if fn is None:
                raise BrokerError(f"{acct.broker} adapter does not implement replace_order")
            return await fn(  # type: ignore[no-any-return]
                account_number,
                broker_order_id,
                quantity=quantity,
                limit_price=limit_price,
                time_in_force=time_in_force,
            )

    async def cancel_order(self, account_number: str, broker_order_id: str) -> BrokerOrderSnapshot:
        acct = await self._active_account(account_number)
        async with self._svc._adapter(acct) as adapter:
            fn: Any = getattr(adapter, "cancel_order", None)
            if fn is None:
                raise BrokerError(f"{acct.broker} adapter does not implement cancel_order")
            return await fn(account_number, broker_order_id)  # type: ignore[no-any-return]

    async def list_orders(self, account_number: str) -> list[BrokerOrderSnapshot]:
        acct = await self._active_account(account_number)
        async with self._svc._adapter(acct) as adapter:
            fn: Any = getattr(adapter, "list_orders", None)
            if fn is None:
                return []
            return await fn(account_number)  # type: ignore[no-any-return]
