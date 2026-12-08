"""Exchange account lifecycle: connect (validate + encrypt), list, balances, revalidate,
disconnect. Exchange-agnostic: everything exchange-specific comes from the
``ExchangeSpec`` registry and ``AccountAdapter`` implementations."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.core.audit import record_audit
from scalper.core.config import Settings
from scalper.core.errors import AppError
from scalper.core.ids import uuid7
from scalper.core.logging import get_logger
from scalper.db.models import (
    ApiCredential,
    Bot,
    ExchangeAccount,
    ExchangeBalanceSnapshot,
    Order,
    Position,
    User,
)
from scalper.domain.enums import (
    BotStatus,
    ExchangeAccountStatus,
    ExchangeEnvironment,
    PositionStatus,
    TradingMode,
)
from scalper.exchanges.base import (
    AccountAdapterFactory,
    Balance,
    ExchangeAuthError,
    ExchangeError,
    ExchangeUnavailable,
    FeeTier,
    KeyPermissions,
    assess_permissions,
)
from scalper.exchanges.registry import UnsupportedExchange, get_spec
from scalper.execution.state_machine import OPEN_STATES
from scalper.security.crypto import KeyRing

log = get_logger("exchanges")

FIELD_KEY = "api_key"
FIELD_SECRET = "api_secret"  # noqa: S105 - field name, not a secret


@dataclass(frozen=True, slots=True)
class ConnectResult:
    account: ExchangeAccount
    key_hint: str
    warnings: list[str]


def _now() -> datetime:
    return datetime.now(UTC)


def _not_found() -> AppError:
    return AppError(404, "not_found", "Exchange account not found")


def _map_exchange_error(exc: ExchangeError) -> AppError:
    if isinstance(exc, ExchangeAuthError):
        return AppError(
            400, "credentials_rejected",
            "The exchange rejected these API credentials (check key, private key, "
            "permissions and IP allowlist).",
        )  # fmt: skip
    if isinstance(exc, ExchangeUnavailable):
        return AppError(
            503, "exchange_unavailable", "The exchange is unreachable. Try again later."
        )
    return AppError(502, "exchange_error", "Unexpected exchange error")


def _permissions_json(perms: KeyPermissions) -> dict[str, object]:
    return {
        "can_view": perms.can_view,
        "can_trade": perms.can_trade,
        "can_transfer": perms.can_transfer,
        "ip_restricted": perms.ip_restricted,
        **perms.details,
    }


class ExchangeAccountService:
    def __init__(
        self,
        db: AsyncSession,
        settings: Settings,
        keyring: KeyRing,
        factory: AccountAdapterFactory,
        *,
        ip: str | None = None,
        request_id: str | None = None,
    ) -> None:
        self.db = db
        self.s = settings
        self.keys = keyring
        self.factory = factory
        self.ip = ip
        self.request_id = request_id

    def _audit(self, action: str, user: User, account_id: uuid.UUID, **details: object) -> None:
        record_audit(
            self.db, action=action, user_id=user.id, entity_type="exchange_account",
            entity_id=account_id, ip_address=self.ip, request_id=self.request_id,
            details=dict(details),
        )  # fmt: skip

    async def _probe(
        self, exchange: str, env: ExchangeEnvironment, api_key: str, api_secret: str
    ) -> tuple[KeyPermissions, FeeTier | None, list[str]]:
        """Ask the exchange (source of truth) what this key can do."""
        adapter = self.factory(exchange, env, api_key, api_secret)
        warnings: list[str] = []
        try:
            perms = await adapter.fetch_key_permissions()
            fee: FeeTier | None = None
            if perms.can_view:
                try:
                    fee = await adapter.fetch_fee_tier()
                except ExchangeError:
                    warnings.append(
                        "Could not read your fee tier; conservative default fees will be used."
                    )
            return perms, fee, warnings
        except ExchangeError as exc:
            raise _map_exchange_error(exc) from None
        finally:
            await adapter.close()

    async def connect(
        self, user: User, *, exchange: str, environment: ExchangeEnvironment, label: str,
        api_key: str, api_secret: str,
    ) -> ConnectResult:  # fmt: skip
        try:
            spec = get_spec(exchange)
        except UnsupportedExchange:
            raise AppError(422, "unsupported_exchange", "This exchange is not supported") from None
        if environment not in spec.user_connectable_environments:
            raise AppError(
                422, "unsupported_environment",
                f"{spec.display_name} accounts can only be connected in: "
                + ", ".join(sorted(e.value for e in spec.user_connectable_environments)),
            )  # fmt: skip
        try:
            api_key, api_secret = spec.normalize_credentials(api_key, api_secret)
        except ValueError as exc:
            # Messages from normalize_credentials are written to be safe to show.
            raise AppError(422, "invalid_credentials_format", str(exc)) from None

        dup = (
            await self.db.execute(
                select(ExchangeAccount.id).where(
                    ExchangeAccount.user_id == user.id,
                    ExchangeAccount.exchange == exchange,
                    ExchangeAccount.environment == environment,
                    ExchangeAccount.label == label,
                    ExchangeAccount.status != ExchangeAccountStatus.REVOKED,
                )
            )
        ).first()
        if dup is not None:
            raise AppError(409, "duplicate_label", "An account with this label already exists")

        perms, fee, warnings = await self._probe(exchange, environment, api_key, api_secret)
        assessment = assess_permissions(perms)
        if not assessment.ok:
            log.info("exchange_connect_rejected", user_id=str(user.id), errors=assessment.errors)
            raise AppError(
                400, "insufficient_or_unsafe_permissions", " ".join(assessment.errors),
                extra={"problems": assessment.errors},
            )  # fmt: skip

        await self._retire_revoked_label(user, exchange, environment, label)
        account_id = uuid7()
        account = ExchangeAccount(
            id=account_id,
            user_id=user.id,
            exchange=exchange,
            environment=environment,
            label=label,
            status=ExchangeAccountStatus.ACTIVE,
            permissions=_permissions_json(perms),
            transfer_enabled=perms.can_transfer,
            portfolio_id=perms.portfolio_id,
            fee_tier=fee.as_json() if fee else {},
            last_validated_at=_now(),
        )
        sealed = self.keys.seal_record(
            str(account_id), {FIELD_KEY: api_key, FIELD_SECRET: api_secret}
        )
        hint = spec.key_hint(api_key)
        self.db.add(account)
        await self.db.flush()
        self.db.add(
            ApiCredential(
                exchange_account_id=account_id,
                key_ciphertext=sealed.fields[FIELD_KEY],
                secret_ciphertext=sealed.fields[FIELD_SECRET],
                data_key_wrapped=sealed.wrapped_data_key,
                master_key_version=sealed.master_key_version,
                key_hint=hint,
            )
        )
        self._audit(
            "exchange_connected", user, account_id, exchange=exchange,
            environment=environment.value, label=label, key_hint=hint,
            portfolio_id=perms.portfolio_id,
        )  # fmt: skip
        await self.db.commit()
        return ConnectResult(account, hint, assessment.warnings + warnings)

    async def _retire_revoked_label(
        self, user: User, exchange: str, env: ExchangeEnvironment, label: str
    ) -> None:
        rows = (
            await self.db.execute(
                select(ExchangeAccount).where(
                    ExchangeAccount.user_id == user.id,
                    ExchangeAccount.exchange == exchange,
                    ExchangeAccount.environment == env,
                    ExchangeAccount.label == label,
                    ExchangeAccount.status == ExchangeAccountStatus.REVOKED,
                )
            )
        ).scalars()
        for acct in rows:
            acct.label = f"{label[:40]}#revoked-{str(acct.id)[-8:]}"

    async def list_accounts(self, user: User) -> list[tuple[ExchangeAccount, str | None]]:
        rows = await self.db.execute(
            select(ExchangeAccount, ApiCredential.key_hint)
            .outerjoin(ApiCredential, ApiCredential.exchange_account_id == ExchangeAccount.id)
            .where(
                ExchangeAccount.user_id == user.id,
                ExchangeAccount.status != ExchangeAccountStatus.REVOKED,
            )
            .order_by(ExchangeAccount.created_at)
        )
        return [(a, h) for a, h in rows.all()]

    async def _owned(self, user: User, account_id: uuid.UUID) -> ExchangeAccount:
        acct = (
            await self.db.execute(
                select(ExchangeAccount).where(
                    ExchangeAccount.id == account_id, ExchangeAccount.user_id == user.id
                )
            )
        ).scalar_one_or_none()
        if acct is None or acct.status is ExchangeAccountStatus.REVOKED:
            raise _not_found()
        return acct

    async def _decrypt(self, acct: ExchangeAccount) -> tuple[str, str]:
        cred = (
            await self.db.execute(
                select(ApiCredential).where(ApiCredential.exchange_account_id == acct.id)
            )
        ).scalar_one_or_none()
        if cred is None or cred.revoked_at is not None:
            raise _not_found()
        plain = self.keys.open_record(
            str(acct.id), cred.data_key_wrapped, cred.master_key_version,
            {FIELD_KEY: cred.key_ciphertext, FIELD_SECRET: cred.secret_ciphertext},
        )  # fmt: skip
        return plain[FIELD_KEY], plain[FIELD_SECRET]

    async def _mark_invalid(self, user: User, acct: ExchangeAccount, reason: str) -> None:
        acct.status = ExchangeAccountStatus.INVALID
        acct.last_error = reason[:512]
        self._audit("exchange_credentials_invalidated", user, acct.id, reason=reason[:200])
        await self.db.commit()

    async def balances(
        self, user: User, account_id: uuid.UUID
    ) -> tuple[ExchangeAccount, list[Balance], datetime]:
        """Fetch balances from the exchange (source of truth) and snapshot them."""
        acct = await self._owned(user, account_id)
        if acct.status is not ExchangeAccountStatus.ACTIVE:
            raise AppError(409, "account_not_active", "Re-validate this exchange account first")
        key, secret = await self._decrypt(acct)
        adapter = self.factory(acct.exchange, acct.environment, key, secret)
        del key, secret
        try:
            bals = await adapter.fetch_balances()
        except ExchangeAuthError:
            await self._mark_invalid(user, acct, "credentials rejected by exchange")
            raise _map_exchange_error(ExchangeAuthError()) from None
        except ExchangeError as exc:
            raise _map_exchange_error(exc) from None
        finally:
            await adapter.close()
        fetched_at = _now()
        for b in bals:
            self.db.add(
                ExchangeBalanceSnapshot(
                    exchange_account_id=acct.id, fetched_at=fetched_at, asset=b.asset,
                    available=b.available, hold=b.hold,
                )
            )  # fmt: skip
        await self.db.commit()
        return acct, bals, fetched_at

    async def revalidate(
        self, user: User, account_id: uuid.UUID
    ) -> tuple[ExchangeAccount, list[str]]:
        acct = await self._owned(user, account_id)
        key, secret = await self._decrypt(acct)
        try:
            perms, fee, warnings = await self._probe(acct.exchange, acct.environment, key, secret)
        except AppError as err:
            if err.code == "credentials_rejected":
                await self._mark_invalid(user, acct, "credentials rejected by exchange")
            raise
        finally:
            del key, secret
        assessment = assess_permissions(perms)
        acct.last_validated_at = _now()
        acct.permissions = _permissions_json(perms)
        acct.transfer_enabled = perms.can_transfer
        acct.portfolio_id = perms.portfolio_id
        if fee:
            acct.fee_tier = fee.as_json()
        acct.status = (
            ExchangeAccountStatus.ACTIVE if assessment.ok else ExchangeAccountStatus.INVALID
        )
        acct.last_error = None if assessment.ok else " ".join(assessment.errors)[:512]
        self._audit("exchange_revalidated", user, acct.id, ok=assessment.ok)
        await self.db.commit()
        if not assessment.ok:
            raise AppError(
                400, "insufficient_or_unsafe_permissions", " ".join(assessment.errors),
                extra={"problems": assessment.errors},
            )  # fmt: skip
        return acct, assessment.warnings + warnings

    async def disconnect(self, user: User, account_id: uuid.UUID) -> None:
        acct = await self._owned(user, account_id)
        active_bot = (
            await self.db.execute(
                select(Bot.id).where(
                    Bot.exchange_account_id == acct.id,
                    Bot.status.in_([BotStatus.RUNNING, BotStatus.STARTING]),
                )
            )
        ).first()
        open_live_exposure = (
            await self.db.execute(
                select(Position.id)
                .join(Bot, Bot.id == Position.bot_id)
                .where(
                    Bot.exchange_account_id == acct.id,
                    Position.mode == TradingMode.LIVE,
                    Position.status != PositionStatus.CLOSED,
                )
                .limit(1)
            )
        ).first()
        open_live_order = (
            await self.db.execute(
                select(Order.id)
                .where(
                    Order.exchange_account_id == acct.id,
                    Order.mode == TradingMode.LIVE,
                    Order.state.in_(list(OPEN_STATES)),
                )
                .limit(1)
            )
        ).first()
        if active_bot is not None or open_live_exposure is not None or open_live_order is not None:
            raise AppError(
                409,
                "account_in_use",
                "Stop all bots and close/cancel live positions and orders before disconnecting",
            )
        cred = (
            await self.db.execute(
                select(ApiCredential).where(ApiCredential.exchange_account_id == acct.id)
            )
        ).scalar_one_or_none()
        if cred is not None:
            # Crypto-shred: destroy ciphertext and wrapped key; keep the row for audit.
            cred.key_ciphertext = b""
            cred.secret_ciphertext = b""
            cred.data_key_wrapped = b""
            cred.revoked_at = _now()
        acct.status = ExchangeAccountStatus.REVOKED
        self._audit("exchange_disconnected", user, acct.id)
        await self.db.commit()
