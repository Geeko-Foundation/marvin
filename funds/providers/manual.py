"""
The manual provider: no bank connection, money is moved by hand and read from a statement file.

Finance exports a statement from the bank as CSV and loads it with ``funds_sync``. Columns:
``transaction_id, date, account, amount, currency, reference, payer``. ``date`` is ISO 8601,
``account`` is the account id the bank shows, and only credits (positive amounts) belong in it.
"""

from __future__ import annotations

import csv
import io
from datetime import datetime, timezone as dt_timezone
from decimal import Decimal, InvalidOperation

from funds.base import FundsProvider, IncomingPayment, NotSupported, ProviderAccount, ProviderError

REQUIRED_COLUMNS = ('transaction_id', 'date', 'account', 'amount', 'currency')


class ManualProvider(FundsProvider):
    provider_id = 'manual'
    label = 'Manual (statement file)'
    capabilities = frozenset({'statements'})

    def __init__(self):
        self._payments: list[IncomingPayment] = []

    def load(self, text: str) -> int:
        """Read a statement from CSV text. Replaces anything loaded before; returns the row count."""
        reader = csv.DictReader(io.StringIO(text))
        missing = [c for c in REQUIRED_COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise ProviderError(f'The statement is missing the column(s): {", ".join(missing)}.')
        payments, seen = [], set()
        for line, row in enumerate(reader, start=2):
            payment = self._row(line, row)
            if payment.external_id in seen:
                raise ProviderError(f'Line {line}: transaction {payment.external_id} appears twice.')
            seen.add(payment.external_id)
            payments.append(payment)
        self._payments = payments
        return len(payments)

    def _row(self, line: int, row: dict) -> IncomingPayment:
        def cell(name):
            return (row.get(name) or '').strip()

        try:
            amount = Decimal(cell('amount'))
        except InvalidOperation:
            raise ProviderError(f'Line {line}: "{cell("amount")}" is not an amount.') from None
        if amount <= 0:
            raise ProviderError(f'Line {line}: only credits belong in the statement, got {amount}.')
        try:
            occurred = datetime.fromisoformat(cell('date'))
        except ValueError:
            raise ProviderError(f'Line {line}: "{cell("date")}" is not an ISO date.') from None
        if occurred.tzinfo is None:
            occurred = occurred.replace(tzinfo=dt_timezone.utc)
        for name in ('transaction_id', 'account', 'currency'):
            if not cell(name):
                raise ProviderError(f'Line {line}: {name} is empty.')
        return IncomingPayment(
            provider=self.provider_id, external_id=cell('transaction_id'), account_external_id=cell('account'),
            amount=amount, currency=cell('currency').upper(), occurred_at=occurred,
            payer_name=cell('payer'), payer_reference=cell('reference'), source='statement',
        )

    def list_incoming(self, account_external_id, since):
        return sorted(
            (p for p in self._payments
             if p.account_external_id == account_external_id and (since is None or p.occurred_at >= since)),
            key=lambda p: p.occurred_at,
        )

    def accounts_in_file(self) -> list[str]:
        return sorted({p.account_external_id for p in self._payments})

    def get_account(self, external_id):
        # A statement holds credits only, so it cannot say what an account holds.
        raise NotSupported('The manual provider cannot read a balance; compare with the bank by hand.')

