"""
Money held per event: accounts, an append-only ledger, and inbound assignments.

This app is provider-neutral and host-independent. It must not import ``tsp`` or any
Wise module. A host object (an event) is attached through a generic link, so ``funds``
never needs to know what an event is.
"""

from decimal import Decimal

from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q, Sum


class AppendOnlyError(Exception):
    """Raised when code tries to change or delete a ledger row."""


class AccountKind(models.TextChoices):
    EVENT = 'event', 'Event'
    POOL = 'pool', 'Funding pool'
    SHARED_INTAKE = 'shared_intake', 'Shared intake'
    SUSPENSE = 'suspense', 'Suspense'
    MAIN = 'main', 'Main'


class FundAccount(models.Model):
    """One place money is held: an event's account, a pool slot, suspense, or the main balance."""

    label = models.CharField(max_length=200)
    kind = models.CharField(max_length=20, choices=AccountKind.choices)
    currency = models.CharField(max_length=3)
    # Which provider holds it and its id there. Blank for a manual account.
    provider = models.CharField(max_length=50, blank=True)
    external_id = models.CharField(max_length=100, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    # The newest incoming payment read from the provider, so the next read starts near it.
    synced_through = models.DateTimeField(null=True, blank=True)
    # What a donor needs to pay into this account (account number, IBAN...), as the provider gave it.
    receiving_details = models.TextField(blank=True)

    # The host object this account belongs to (an event), kept generic on purpose.
    owner_type = models.ForeignKey(ContentType, on_delete=models.PROTECT, null=True, blank=True)
    owner_id = models.PositiveIntegerField(null=True, blank=True)
    owner = GenericForeignKey('owner_type', 'owner_id')

    class Meta:
        ordering = ['kind', 'label']
        constraints = [
            models.UniqueConstraint(
                fields=['provider', 'external_id'], condition=~Q(external_id=''),
                name='funds_account_provider_external_unique',
            ),
        ]

    def __str__(self):
        return f'{self.label} ({self.currency})'

    @property
    def balance(self) -> Decimal:
        """Ledger sum: money in minus money out, in the account's currency."""
        totals = dict(
            self.entries.values_list('direction').annotate(total=Sum('amount')),
        )
        return totals.get(Direction.IN, Decimal('0')) - totals.get(Direction.OUT, Decimal('0'))


class Direction(models.TextChoices):
    IN = 'in', 'In'
    OUT = 'out', 'Out'


class EntryStatus(models.TextChoices):
    HELD = 'held', 'Held'
    MATCHED = 'matched', 'Matched'
    SWEPT = 'swept', 'Swept'
    PAID = 'paid', 'Paid'
    MOVED = 'moved', 'Moved'
    RETURNED = 'returned', 'Returned'
    REVERSED = 'reversed', 'Reversed'
    # Written by reconciliation. A disagreement carries no money; a correction brings the ledger
    # into line with the provider and says why.
    DISAGREEMENT = 'disagreement', 'Disagreement'
    CORRECTED = 'corrected', 'Correction'


class EntrySource(models.TextChoices):
    WEBHOOK = 'webhook', 'Webhook'
    STATEMENT = 'statement', 'Statement'
    MANUAL = 'manual', 'Manual'
    PAYMENT = 'payment', 'Payment'
    RECONCILIATION = 'reconciliation', 'Reconciliation'


class _AppendOnlyQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise AppendOnlyError('Ledger entries cannot be changed. Add a reversing entry.')

    def delete(self):
        raise AppendOnlyError('Ledger entries cannot be deleted. Add a reversing entry.')


class LedgerEntry(models.Model):
    """
    One movement of money. Never edited or deleted: a correction is a new row.

    ``(provider, external_id)`` is unique when set, so a repeated webhook or a retried
    statement import cannot create a second row.
    """

    account = models.ForeignKey(FundAccount, on_delete=models.PROTECT, related_name='entries')
    direction = models.CharField(max_length=3, choices=Direction.choices)
    amount = models.DecimalField(
        max_digits=14, decimal_places=2, validators=[MinValueValidator(Decimal('0.01'))],
    )
    currency = models.CharField(max_length=3)
    description = models.CharField(max_length=300, blank=True)
    status = models.CharField(max_length=20, choices=EntryStatus.choices, default=EntryStatus.MATCHED)
    source = models.CharField(max_length=20, choices=EntrySource.choices, default=EntrySource.MANUAL)
    # Which matching rule placed it here ("account and reference", "manual assignment", ...).
    matched_by = models.CharField(max_length=100, blank=True)

    provider = models.CharField(max_length=50, blank=True)
    external_id = models.CharField(max_length=100, blank=True)
    occurred_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    # The event account this money belongs to, once matching has decided. A sweep moves it there.
    allocated_to = models.ForeignKey(
        FundAccount, on_delete=models.PROTECT, null=True, blank=True, related_name='allocated_entries',
    )

    # Both halves of a movement between accounts carry the same id.
    movement_id = models.CharField(max_length=64, blank=True, db_index=True)
    reversal_of = models.ForeignKey(
        'self', on_delete=models.PROTECT, null=True, blank=True, related_name='reversals',
    )

    # Set when money arrived in another currency and was converted.
    original_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    original_currency = models.CharField(max_length=3, blank=True)
    rate = models.DecimalField(max_digits=14, decimal_places=6, null=True, blank=True)
    fee = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)

    # Cleared when the event is archived; everything above is kept.
    payer_name = models.CharField(max_length=200, blank=True)
    payer_reference = models.CharField(max_length=140, blank=True)

    objects = _AppendOnlyQuerySet.as_manager()

    class Meta:
        ordering = ['-occurred_at', '-pk']
        constraints = [
            models.UniqueConstraint(
                fields=['provider', 'external_id'], condition=~Q(external_id=''),
                name='funds_entry_provider_external_unique',
            ),
        ]
        verbose_name_plural = 'ledger entries'

    def __str__(self):
        sign = '+' if self.direction == Direction.IN else '−'
        return f'{sign}{self.amount} {self.currency} · {self.account.label}'

    @property
    def signed_amount(self) -> Decimal:
        return self.amount if self.direction == Direction.IN else -self.amount

    @property
    def is_reversed(self) -> bool:
        return self.reversals.exists()

    def save(self, *args, **kwargs):
        if self.pk is not None and not self._state.adding:
            raise AppendOnlyError('Ledger entries cannot be changed. Add a reversing entry.')
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnlyError('Ledger entries cannot be deleted. Add a reversing entry.')


class InboundAssignment(models.Model):
    """History of which event a pool account served, and when. Never overwritten."""

    account = models.ForeignKey(FundAccount, on_delete=models.PROTECT, related_name='assignments')
    owner_type = models.ForeignKey(ContentType, on_delete=models.PROTECT)
    owner_id = models.PositiveIntegerField()
    owner = GenericForeignKey('owner_type', 'owner_id')
    owner_label = models.CharField(max_length=200)
    valid_from = models.DateTimeField()
    valid_until = models.DateTimeField()
    quarantine_until = models.DateTimeField()

    class Meta:
        ordering = ['-valid_from']

    def __str__(self):
        return f'{self.account.label} → {self.owner_label}'


class PoolWaiting(models.Model):
    """An event waiting for an inbound pool account because none was free. Handled oldest first."""

    owner_type = models.ForeignKey(ContentType, on_delete=models.PROTECT)
    owner_id = models.PositiveIntegerField()
    owner = GenericForeignKey('owner_type', 'owner_id')
    owner_label = models.CharField(max_length=200)
    currency = models.CharField(max_length=3)
    valid_from = models.DateTimeField()
    valid_until = models.DateTimeField()
    provider = models.CharField(max_length=50, blank=True)
    requested_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['requested_at', 'pk']

    def __str__(self):
        return f'{self.owner_label} waiting for a {self.currency} account'


class BalanceEvent(models.Model):
    """
    A provider's notice that an account was credited or debited, kept so finance can see what the
    provider reported and whether Marvin explains it. A notice no ledger entry explains means money
    moved by someone else (for example in the provider's own app).
    """

    account = models.ForeignKey(FundAccount, on_delete=models.PROTECT, related_name='balance_events')
    provider = models.CharField(max_length=50)
    delivery_id = models.CharField(max_length=100, blank=True)
    direction = models.CharField(max_length=3, choices=Direction.choices)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=3)
    balance_after = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    occurred_at = models.DateTimeField()
    received_at = models.DateTimeField(auto_now_add=True)
    reference = models.CharField(max_length=140, blank=True)
    channel = models.CharField(max_length=60, blank=True)
    step_id = models.CharField(max_length=100, blank=True)
    # Whether a ledger entry of Marvin's accounts for it, and what said so.
    explained = models.BooleanField(default=False)
    explanation = models.CharField(max_length=200, blank=True)
    # Set once a person has dealt with the disagreement it belongs to.
    acknowledged = models.BooleanField(default=False)

    class Meta:
        ordering = ['-occurred_at', '-pk']
        constraints = [
            models.UniqueConstraint(fields=['provider', 'delivery_id'], condition=~Q(delivery_id=''),
                                    name='funds_balanceevent_delivery_unique'),
        ]

    def __str__(self):
        return f'{self.get_direction_display()} {self.amount} {self.currency} on {self.account.label}'

    @property
    def summary(self) -> str:
        word = 'credit' if self.direction == Direction.IN else 'debit'
        text = f'{word} of {self.amount:.2f} {self.currency} at {self.occurred_at:%-d %b %H:%M} UTC'
        if self.channel:
            text += f' ({self.channel})'
        if self.reference:
            text += f', reference {self.reference}'
        if self.balance_after is not None:
            text += f', balance then {self.balance_after:.2f}'
        return text


class ReconciliationRun(models.Model):
    """The result of one weekly check, kept so finance can read it later."""

    ran_at = models.DateTimeField()
    notes = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ['-ran_at']

    @property
    def difference_count(self) -> int:
        return sum(1 for line in self.lines.all() if line.difference != 0)


class ReconciliationLine(models.Model):
    run = models.ForeignKey(ReconciliationRun, on_delete=models.CASCADE, related_name='lines')
    account = models.ForeignKey(FundAccount, on_delete=models.PROTECT, related_name='+')
    ledger_balance = models.DecimalField(max_digits=14, decimal_places=2)
    provider_balance = models.DecimalField(max_digits=14, decimal_places=2)

    class Meta:
        ordering = ['account__kind', 'account__label']

    @property
    def difference(self) -> Decimal:
        return self.provider_balance - self.ledger_balance
