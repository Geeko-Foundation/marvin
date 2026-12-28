"""
The plug-in interface for banks and payment providers that hold event money.

Nothing here knows about a particular bank. A provider is loaded from
``settings.FUNDS_PROVIDERS`` by ``funds.registry``. Wise-specific code lives in the Wise
modules, not here (see CLAUDE.md).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal


class ProviderError(Exception):
    """The provider refused, could not be reached, or sent something unusable."""


class NotSupported(ProviderError):
    """This provider does not do what was asked. Callers check ``capabilities`` first."""


@dataclass(frozen=True)
class ProviderAccount:
    """What the provider says about one account (a Wise jar, a balance, a sub-account)."""

    external_id: str
    label: str
    currency: str
    balance: Decimal
    # False when the provider has put the money to work (for example invested it), so it
    # cannot be moved through the API. Providers with no such idea always say True.
    usable: bool = True
    # Free text for the screens, for example the account details donors should pay to.
    receiving_details: str = ''
    # True for the provider's own main balance (one per currency), as opposed to an account we opened.
    standard: bool = False


@dataclass(frozen=True)
class IncomingPayment:
    """One credit, in a form every provider can produce. Amounts are positive."""

    provider: str
    external_id: str            # the provider's id for this payment; unique per provider
    account_external_id: str    # which of our accounts it arrived in
    amount: Decimal
    currency: str
    occurred_at: datetime
    payer_name: str = ''
    payer_reference: str = ''   # what the payer wrote; matching (T8) decides what it means
    source: str = 'statement'   # a funds.models.EntrySource value


@dataclass(frozen=True)
class BalanceChange:
    """A provider's notice that one account was credited or debited, by whatever means."""

    provider: str
    external_id: str            # the account that changed
    direction: str              # 'in' (credit) or 'out' (debit)
    amount: Decimal             # positive
    currency: str
    occurred_at: datetime
    balance_after: Decimal | None = None
    reference: str = ''
    channel: str = ''           # the provider's own label for the kind of transaction
    step_id: str = ''
    delivery_id: str = ''


@dataclass(frozen=True)
class Conversion:
    """The result of moving money between two accounts of different currencies."""

    external_id: str
    source_amount: Decimal
    source_currency: str
    target_amount: Decimal
    target_currency: str
    rate: Decimal
    fee: Decimal | None = None   # in the source currency, when the provider says


class FundsProvider(ABC):
    """
    A place event money can be held, moved and read back from.

    Providers do the bank part only. Which event a payment belongs to, and what to do about it,
    is decided in ``funds``, the same way for every provider.
    """

    provider_id: str = ''
    label: str = ''
    # What this provider can do. Anything not listed raises NotSupported.
    #   create_accounts  open a new account
    #   receive_payments give an account details that donors can pay into
    #   move             move money between accounts, idempotently
    #   statements       list incoming payments since a time
    #   convert          move money between accounts of different currencies
    #   list_accounts    list the provider's accounts, so a main balance can be chosen
    capabilities: frozenset[str] = frozenset()

    def can(self, capability: str) -> bool:
        return capability in self.capabilities

    def _require(self, capability: str) -> None:
        if not self.can(capability):
            raise NotSupported(f'{self.label or self.provider_id} does not support {capability}.')

    @abstractmethod
    def get_account(self, external_id: str) -> ProviderAccount:
        """Read one account, including its balance, from the provider."""

    def list_accounts(self) -> list[ProviderAccount]:
        """Every account the provider holds for us, main balances marked ``standard``."""
        raise NotSupported(f'{self.label or self.provider_id} does not support list_accounts.')

    def receiving_details_for(self, external_id: str, currency: str) -> str:
        """The details donors pay to for an account that already exists. Used to adopt a pool account."""
        raise NotSupported(f'{self.label or self.provider_id} does not support receive_payments for an existing account.')

    def issued_details(self) -> dict[str, str]:
        """The payment details the provider has already issued, by the id of the account they pay into."""
        raise NotSupported(f'{self.label or self.provider_id} cannot list payment details.')

    def rename_account(self, external_id: str, label: str) -> None:
        """Change the name an account has at the provider."""
        raise NotSupported(f'{self.label or self.provider_id} cannot rename accounts.')

    def create_account(
        self, label: str, currency: str, *, receives_payments: bool = False, idempotency_key: str = '',
    ) -> ProviderAccount:
        """Open an account. The same ``idempotency_key`` must never open a second one."""
        raise NotSupported(f'{self.label or self.provider_id} does not support create_accounts.')

    def move(
        self, source_id: str, target_id: str, amount: Decimal, currency: str, *, idempotency_key: str,
    ) -> str:
        """Move money between two accounts and return the provider's id for the movement.

        Calling again with the same ``idempotency_key`` must not move money twice.
        """
        raise NotSupported(f'{self.label or self.provider_id} does not support move.')

    def convert(
        self, source_id: str, target_id: str, amount: Decimal, source_currency: str, target_currency: str,
        *, idempotency_key: str,
    ) -> Conversion:
        """Convert ``amount`` of the source currency and put the result in the target account.

        Calling again with the same ``idempotency_key`` must not convert twice.
        """
        raise NotSupported(f'{self.label or self.provider_id} does not support convert.')

    def list_incoming(self, account_external_id: str, since: datetime | None) -> list[IncomingPayment]:
        """Credits to one account since a time, oldest first. Repeats are harmless."""
        raise NotSupported(f'{self.label or self.provider_id} does not support statements.')
