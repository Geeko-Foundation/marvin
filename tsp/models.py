import os
import re
import uuid
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib.contenttypes.fields import GenericRelation
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models, transaction
from django.utils import timezone

from marvin.audit import AuditModel


class RequestState(models.TextChoices):
    """Travel request workflow states."""

    DRAFT = 'draft', 'Draft'
    SUBMITTED = 'submitted', 'Submitted'
    APPROVED = 'approved', 'Approved'
    REJECTED = 'rejected', 'Rejected'
    ACCEPTED = 'accepted', 'Accepted'
    SUBMITTED_FOR_PAYMENT = 'submitted_for_payment', 'Submitted for Payment'
    PAID = 'paid', 'Paid'
    CANCELLED = 'cancelled', 'Cancelled'


# What a payment record's status is once the money has actually gone.
SETTLED_PAYMENT_STATUSES = ('success', 'completed')


class ExpenseCategory(models.TextChoices):
    """Expense line-item categories on a travel request."""

    FLIGHT = 'flight', 'Flight'
    TRAIN = 'train', 'Train or Bus'
    LODGING = 'lodging', 'Lodging'
    # Local and public transport, and anything approved as a policy exception.
    OTHER = 'other', 'Other'


# Costs the travel policy leaves out, which an event can choose to cover.
OPTIONAL_EXPENSE_CATEGORIES = [
    ('visa', 'Visa fees'),
    ('registration', 'Registration fee'),
]


class RequestType(models.TextChoices):
    """What a request is for; the code is the prefix of its reference."""

    TSR = 'TSR', 'Travel Support Request'


class RequestCounter(models.Model):
    """
    The last number handed out for each request type.

    The number in a reference comes from here, not from the primary key, so it
    survives a restore or a re-import that renumbers rows. Numbers are never
    reused: deleting a request leaves a gap.
    """

    request_type = models.CharField(max_length=8, primary_key=True)
    last_number = models.PositiveIntegerField()

    @classmethod
    def allocate(cls, request_type):
        """Reserve and return the next number. Call inside the saving transaction."""
        cls.objects.get_or_create(
            request_type=request_type,
            defaults={'last_number': settings.REQUEST_NUMBER_START - 1},
        )
        # One UPDATE takes the row lock (or SQLite's write lock) before the read,
        # so two requests created at once cannot be given the same number.
        cls.objects.filter(request_type=request_type).update(last_number=models.F('last_number') + 1)
        return cls.objects.get(request_type=request_type).last_number

    def __str__(self):
        return f'{self.request_type}: {self.last_number}'


class DocumentKind(models.TextChoices):
    """Required and optional document types attached to a request."""

    RECEIPT = 'receipt', 'Receipt'
    INVOICE = 'invoice', 'Invoice'
    SIGNED_FORM = 'signed_form', 'Signed Form'
    # Made by Marvin when the agreement is signed (receipts.csv); never uploaded by hand.
    RECEIPT_DATA = 'receipt_data', 'Receipt data'


class Event(AuditModel):
    """Conference or event that requestors may apply for travel support."""

    name = models.CharField(max_length=200)
    # When the picture in EventPicture was last set; empty means no picture. Also busts browser caches.
    picture_at = models.DateTimeField(null=True, blank=True, editable=False)
    location = models.CharField(max_length=200)
    # Two-letter country code (ISO 3166), used to name the event's money account. EU when left out.
    country = models.CharField(
        max_length=2, blank=True, default='EU', validators=[RegexValidator(r'^[A-Za-z]{2}$', 'Use a two-letter country code, such as DE.')],
    )
    start_date = models.DateField()
    end_date = models.DateField()
    accepting_requests = models.BooleanField(default=True)
    # Optional category values, or names the event added, on top of the policy's.
    extra_expense_categories = models.JSONField(default=list, blank=True)
    budget = models.DecimalField(max_digits=12, decimal_places=2, blank=True, null=True)
    budget_currency = models.CharField(max_length=3, default='EUR')
    # What whoever proposed the event thinks it needs; the committee sets the budget.
    suggested_budget = models.DecimalField(max_digits=12, decimal_places=2, blank=True, null=True)
    # Who proposed it, while it waits for the committee to review it; cleared on review.
    # The audit log keeps who proposed it after that.
    proposed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='proposed_events',
    )
    # Share of each requested amount, in percent, that reviews start from.
    approval_percent = models.PositiveSmallIntegerField(
        default=100, validators=[MinValueValidator(1), MaxValueValidator(100)],
    )
    url = models.URLField(blank=True)
    description = models.TextField(blank=True)
    # Both deadlines are dates, and the cut-off is midnight UTC as that date
    # starts, so an event closes everywhere at the same moment.
    requests_open_until = models.DateField(blank=True, null=True)
    reimbursements_open_until = models.DateField(blank=True, null=True)
    visa_letters_offered = models.BooleanField(default=False)
    # People the committee lets review this event's requests, within its budget.
    organizers = models.ManyToManyField(
        settings.AUTH_USER_MODEL, blank=True, related_name='organised_events',
    )

    # How long after the event an organiser keeps their rights, so late
    # requests can still be dealt with but the role does not linger.
    ORGANISER_DAYS_AFTER = 90

    class Meta:
        ordering = ['-start_date']

    def __str__(self):
        return self.name

    @property
    def is_past(self):
        """True when the event end date is before today."""
        return self.end_date < timezone.now().date()

    def reimbursement_deadline(self):
        """
        The last day a reimbursement can be submitted for this event.

        Falls back to the organisation's window, which is settings
        REIMBURSEMENT_WINDOW_DAYS after the event ends.
        """
        if self.reimbursements_open_until:
            return self.reimbursements_open_until
        window = getattr(settings, 'REIMBURSEMENT_WINDOW_DAYS', 30)
        return self.end_date + timedelta(days=window)

    def days_left_to_claim(self):
        """Days remaining to submit a reimbursement; negative once it has passed."""
        return (self.reimbursement_deadline() - timezone.now().date()).days

    def reimbursement_window_closed(self):
        """True when the deadline for claiming has gone by."""
        return self.days_left_to_claim() < 0

    def is_open_for_requests(self):
        """
        True when someone may still apply for support.

        The checkbox is the committee's manual switch; the date closes the
        event on its own so nobody has to remember to untick it.
        """
        # Every date counts to the end of its day.
        return self.accepting_requests and timezone.now().date() <= self.requests_close_by()

    def requests_close_by(self):
        """
        The last day anyone may apply. A close date the committee sets wins,
        even after the event, so late applications can be let in; without one
        it is a grace period after the event ends.
        """
        return self.requests_open_until or self.end_date + timedelta(days=settings.REQUEST_GRACE_DAYS)

    @classmethod
    def open_for_requests(cls):
        """The events is_open_for_requests() is true for, as a queryset."""
        today = timezone.now().date()
        last_end = today - timedelta(days=settings.REQUEST_GRACE_DAYS)
        return cls.objects.filter(accepting_requests=True).filter(
            models.Q(requests_open_until__gte=today)
            | models.Q(requests_open_until__isnull=True, end_date__gte=last_end),
        )

    def _live_requests(self):
        """Requests that still count against the budget."""
        if 'requests' in getattr(self, '_prefetched_objects_cache', {}):
            # A page that prefetched the requests, such as the dashboard's
            # event summaries, asks nothing more.
            return [r for r in self.requests.all() if r.state not in (RequestState.REJECTED, RequestState.CANCELLED)]
        return self.requests.exclude(
            state__in=[RequestState.REJECTED, RequestState.CANCELLED],
        ).prefetch_related('expenses')

    def approved_against_budget(self):
        """What has been approved in the budget's own currency."""
        total = Decimal('0')
        for travel_request in self._live_requests():
            for currency, amount in travel_request.totals_approved():
                if currency == self.budget_currency:
                    total += amount
        return total

    def approved_in_other_currencies(self):
        """
        Approved amounts this budget cannot draw down, per currency.

        Converting them needs a rate and a decision, so they are reported
        beside the budget rather than folded into it.
        """
        totals = {}
        for travel_request in self._live_requests():
            for currency, amount in travel_request.totals_approved():
                if currency != self.budget_currency:
                    totals[currency] = totals.get(currency, Decimal('0')) + amount
        return sorted(totals.items())

    def paid_by_currency(self):
        """
        What has actually left the account for this event, per currency.

        Read from the payment records rather than the request state, so a
        request marked paid by hand without a payment behind it does not
        count as money spent.
        """
        from django.contrib.contenttypes.models import ContentType

        from payments.models import PaymentRecord

        content_type = ContentType.objects.get_for_model(TravelRequest)
        records = PaymentRecord.objects.filter(
            content_type=content_type,
            object_id__in=self.requests.values_list('pk', flat=True),
            status__in=SETTLED_PAYMENT_STATUSES,
        )
        totals = {}
        for record in records:
            totals[record.currency] = totals.get(record.currency, Decimal('0')) + record.amount
        return sorted(totals.items())

    def expense_categories(self):
        """The categories requesters for this event can claim, as (value, label)."""
        optional = dict(OPTIONAL_EXPENSE_CATEGORIES)
        return ExpenseCategory.choices + [
            (value, optional.get(value, value)) for value in self.extra_expense_categories
        ]

    def share_of(self, amount):
        """The part of a requested amount this event normally covers."""
        return (amount * self.approval_percent / 100).quantize(Decimal('0.01'))

    @classmethod
    def organised_by(cls, user):
        """Events ``user`` organises and still has the rights for."""
        cutoff = timezone.now().date() - timedelta(days=cls.ORGANISER_DAYS_AFTER)
        return cls.objects.filter(organizers=user, end_date__gte=cutoff)

    def is_organised_by(self, user):
        return Event.organised_by(user).filter(pk=self.pk).exists()

    def budget_remaining(self):
        """What is left of the budget, or None when none is set."""
        if self.budget is None:
            return None
        return self.budget - self.approved_against_budget()


class TravelRequest(AuditModel):
    """A requestor's application for travel support to a specific event."""

    # Protected, as are the history, comments and documents below: they are
    # the record of money paid and decisions made, so a person who leaves is
    # switched off rather than deleted.
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='travel_requests',
    )

    # Together these make the reference people quote, as in TSR-001000. The number
    # comes from RequestCounter and is fixed when the request is created.
    request_type = models.CharField(
        max_length=8, choices=RequestType.choices, default=RequestType.TSR, editable=False,
    )
    number = models.PositiveIntegerField(editable=False)

    # Protected, so deleting an event can never take its requests and their payments with it.
    event = models.ForeignKey(Event, on_delete=models.PROTECT, related_name='requests')
    talk_url = models.URLField(blank=True, null=True)
    talk_title = models.CharField(max_length=300, blank=True, null=True)
    description = models.TextField()
    state = models.CharField(
        max_length=30,
        choices=RequestState.choices,
        default=RequestState.DRAFT,
    )
    approved_at = models.DateTimeField(blank=True, null=True)
    # The share of the request the committee approved at, in percent.
    approval_percent = models.PositiveSmallIntegerField(blank=True, null=True)
    accepted_at = models.DateTimeField(blank=True, null=True)
    accepted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name='accepted_requests',
    )
    # Set by the committee when approving: how much may be paid before the
    # event, for people who can't front the costs themselves.
    advance_amount = models.DecimalField(max_digits=10, decimal_places=2, blank=True, null=True)
    advance_currency = models.CharField(max_length=3, blank=True, null=True)
    advance_requested_at = models.DateTimeField(blank=True, null=True)
    # The committee's permission to claim before the event has started.
    early_claim_allowed = models.BooleanField(default=False)
    # The tightest claim reminder already sent, in days left, so none repeats.
    claim_reminder_days = models.PositiveSmallIntegerField(blank=True, null=True)
    # When finance confirmed an overpaid advance came back.
    refund_settled_at = models.DateTimeField(blank=True, null=True)
    payments = GenericRelation(
        'payments.PaymentRecord',
        content_type_field='content_type',
        object_id_field='object_id',
    )

    class Meta:
        ordering = ['-updated_at']
        constraints = [
            models.UniqueConstraint(fields=['request_type', 'number'], name='unique_request_number'),
        ]

    def __str__(self):
        return f'{self.reference} · {self.event.name}'

    def save(self, *args, **kwargs):
        if self._state.adding and self.number is None:
            with transaction.atomic():
                self.number = RequestCounter.allocate(self.request_type)
                super().save(*args, **kwargs)
            return
        super().save(*args, **kwargs)

    @classmethod
    def live_for(cls, user):
        """The user's requests that were not rejected or cancelled."""
        return cls.objects.filter(user=user).exclude(state__in=(RequestState.REJECTED, RequestState.CANCELLED))

    @property
    def is_editable_by_requester(self):
        """True while the request is still in draft or submitted (pre-review edit)."""
        return self.state in (RequestState.DRAFT, RequestState.SUBMITTED)

    def has_been_approved(self):
        """Approved and still going ahead, so its amounts are ones worth printing and signing."""
        return self.state in (
            RequestState.APPROVED, RequestState.ACCEPTED,
            RequestState.SUBMITTED_FOR_PAYMENT, RequestState.PAID,
        )

    def _open_payments(self, purpose):
        return self.payments.filter(purpose=purpose).exclude(status__in=['failed', 'cancelled'])

    def can_change_amounts(self):
        """
        Approved or accepted, and no money has moved yet.

        Changing the amounts then sends the request back for review. Once an
        advance is out, the amounts it was based on have to stay put.
        """
        return (
            self.state in (RequestState.APPROVED, RequestState.ACCEPTED)
            and not self.payments.exclude(status__in=['failed', 'cancelled']).exists()
        )

    def can_take_back_from_payment(self):
        """Submitted for payment, and finance hasn't started paying it."""
        return (
            self.state == RequestState.SUBMITTED_FOR_PAYMENT
            and not self._open_payments('payment').exists()
        )

    def advance_payment(self):
        """The advance that has actually been paid, if any."""
        # Filtered in Python, like payment below, so a list that prefetched payments asks nothing more.
        records = [p for p in self.payments.all() if p.purpose == 'advance' and p.status in SETTLED_PAYMENT_STATUSES]
        return max(records, key=lambda p: p.created_at, default=None)

    def can_claim_now(self):
        """Claims open when the event starts, or earlier where the committee allows it."""
        return self.early_claim_allowed or self.event.start_date <= timezone.now().date()

    def can_request_advance(self):
        return (
            self.state == RequestState.ACCEPTED
            and self.advance_amount is not None
            and self.advance_requested_at is None
        )

    def awaiting_advance(self):
        """Asked for and not yet paid, nor being paid."""
        return (
            self.state == RequestState.ACCEPTED
            and self.advance_requested_at is not None
            and not self._open_payments('advance').exists()
        )

    def amount_still_to_pay(self):
        """What finance still owes per currency once any advance is taken off."""
        totals = dict(self.totals_payable())
        advance = self.advance_payment()
        if advance:
            totals[advance.currency] = totals.get(advance.currency, Decimal('0')) - advance.amount
        return sorted(totals.items())

    def amounts_to_pay(self):
        """The currencies in which finance still has something to send."""
        return [(code, amount) for code, amount in self.amount_still_to_pay() if amount > 0]

    def amount_owed_back(self):
        """
        ``(currency, amount)`` the requester owes after an advance, or None.

        Either the advance came to more than the costs, or the trip was
        cancelled or rejected after it was paid.
        """
        advance = self.advance_payment()
        if advance is None or self.refund_settled_at:
            return None
        if self.state in (RequestState.CANCELLED, RequestState.REJECTED):
            owed = advance.amount
        elif self.state in (RequestState.SUBMITTED_FOR_PAYMENT, RequestState.PAID):
            owed = -dict(self.amount_still_to_pay()).get(advance.currency, Decimal('0'))
        else:
            return None
        return (advance.currency, owed) if owed > 0 else None

    def advance_covers_costs(self):
        """Nothing left to pay because the advance already covered it."""
        return (
            self.state == RequestState.SUBMITTED_FOR_PAYMENT
            and self.advance_payment() is not None
            and all(amount <= 0 for _, amount in self.amount_still_to_pay())
        )

    # Which amount and currency field each total reads.
    AMOUNT_FIELDS = {
        'estimated': ('estimated_amount', 'estimated_currency'),
        'approved': ('approved_amount', 'approved_currency'),
        'actual': ('actual_amount', 'actual_currency'),
    }

    def totals_by_currency(self, kind):
        """
        Sum one kind of amount per currency.

        A request may mix currencies, so there is no single total. Returns a
        list of ``(currency, amount)`` sorted by currency, which templates can
        loop over.
        """
        amount_field, currency_field = self.AMOUNT_FIELDS[kind]
        totals = {}
        for expense in self.expenses.all():
            amount = getattr(expense, amount_field)
            if amount is None:
                continue
            currency = getattr(expense, currency_field) or expense.estimated_currency
            totals[currency] = totals.get(currency, 0) + amount
        return sorted(totals.items())

    def totals_estimated(self):
        """Estimated totals per currency."""
        return self.totals_by_currency('estimated')

    def totals_approved(self):
        """Approved totals per currency."""
        return self.totals_by_currency('approved')

    def totals_actual(self):
        """Reported actual totals per currency."""
        return self.totals_by_currency('actual')

    def totals_payable(self):
        """What finance owes per currency, line by line."""
        totals = {}
        for expense in self.expenses.all():
            amount = expense.payable_amount()
            if amount is None:
                continue
            currency = expense.approved_currency or expense.estimated_currency
            totals[currency] = totals.get(currency, 0) + amount
        return sorted(totals.items())

    def payment_currency(self):
        """
        The one currency this request can be paid in, or ``None`` if it mixes.

        A transfer moves one currency, so a mixed request cannot be paid as a
        single payment without someone deciding on a rate.
        """
        totals = self.totals_payable()
        return totals[0][0] if len(totals) == 1 else None

    def payout_currency(self):
        """The currency of the requester's bank account, which every payment to them is sent in."""
        profile = getattr(self.user, 'profile', None)
        return profile.banking_currency if profile and profile.wise_account_id else None

    def in_payout_currency(self, totals):
        """
        ``(currency, amount, conversion)`` for paying ``totals`` as one transfer.

        Whatever currencies the costs were in, the requester is paid in the
        currency of their bank account. Other currencies are converted at the
        90-day average rate, and ``conversion`` records each amount and rate
        used. Raises ``ValueError`` when no rate is stored for a pair.
        """
        from tsp.services.exchange_rates import summary, window_end_for

        target = self.payout_currency() or max(totals, key=lambda item: item[1])[0]
        end = window_end_for(self.event)
        total = Decimal('0')
        conversion = {}
        for code, amount in totals:
            if code == target:
                total += amount
                continue
            rates = summary(code, target, end)
            if rates is None:
                raise ValueError(f'No {code} to {target} exchange rate is stored, so {self.reference} cannot be '
                                 'converted. Try again once the daily rates have been fetched.')
            rate = rates.average.quantize(Decimal('0.00000001'))
            total += (amount * rate).quantize(Decimal('0.01'))
            conversion[code] = {'amount': str(amount), 'rate': str(rate), 'rate_date': end.isoformat()}
        return target, total, conversion

    def payout_preview(self, totals=None):
        """What the requester will receive when it differs from what they asked in, for the pages."""
        totals = totals or self.amounts_to_pay() or self.totals_estimated()
        target = self.payout_currency()
        if not totals or (len(totals) == 1 and totals[0][0] == (target or totals[0][0])):
            return None
        try:
            currency, amount, _ = self.in_payout_currency(totals)
        except ValueError as problem:
            return {'error': str(problem)}
        return {'currency': currency, 'amount': amount}

    def has_mixed_currencies(self):
        """True when the approved lines are not all in the same currency."""
        return len(self.totals_payable()) > 1

    @property
    def reference(self):
        """
        The number people quote for this request, as in TSR-001000.

        The same string is used on the page, in notifications and as the Wise
        transfer reference, so a comment, an email and a bank statement all
        name the request the same way.
        """
        if self.number is None:
            return self.request_type
        return f'{self.request_type}-{self.number:06d}'

    def total_actual(self):
        """Sum of what the trip actually cost, as reported with the receipts."""
        return sum(e.actual_amount or 0 for e in self.expenses.all())

    def has_all_actual_amounts(self):
        """True when every approved line has its actual cost reported."""
        lines = [e for e in self.expenses.all() if e.approved_amount is not None]
        return bool(lines) and all(e.actual_amount is not None for e in lines)

    def expenses_needing_a_decision(self):
        """Lines whose receipt currency differs from the approved currency."""
        return [e for e in self.expenses.all() if e.has_currency_mismatch()]

    def has_all_required_documents(self):
        """True when receipt, invoice, and signed form are all uploaded."""
        kinds = set(self.documents.values_list('kind', flat=True))
        required = {DocumentKind.RECEIPT, DocumentKind.INVOICE, DocumentKind.SIGNED_FORM}
        return required.issubset(kinds)

    def missing_document_kinds(self):
        """Return human-readable labels for required documents not yet uploaded."""
        kinds = set(self.documents.values_list('kind', flat=True))
        required = [
            (DocumentKind.RECEIPT, 'Receipt'),
            (DocumentKind.INVOICE, 'Invoice'),
            (DocumentKind.SIGNED_FORM, 'Signed Form'),
        ]
        return [label for kind, label in required if kind not in kinds]

    @property
    def payment(self):
        """Most recent payment record. A batch export is not a payment, so it is skipped."""
        # Filtered in Python so a list page that prefetched payments asks nothing more.
        records = [p for p in self.payments.all() if p.status != 'exported']
        return max(records, key=lambda p: p.created_at, default=None)

    def totals_paid(self):
        """``[(currency, amount)]`` for everything paid, the advance included."""
        totals = {}
        for payment in self.payments.all():
            if payment.status in SETTLED_PAYMENT_STATUSES:
                totals[payment.currency] = totals.get(payment.currency, Decimal('0')) + payment.amount
        return sorted(totals.items())

    @property
    def settled_payment(self):
        """The latest payment that actually went through, for totals and reports."""
        records = [p for p in self.payments.all() if p.status in SETTLED_PAYMENT_STATUSES]
        return max(records, key=lambda p: p.created_at, default=None)


def request_owing_money(user):
    """The first of ``user``'s requests with an advance still to pay back."""
    candidates = TravelRequest.objects.filter(
        user=user, payments__purpose='advance', refund_settled_at__isnull=True,
    ).distinct()
    return next((r for r in candidates if r.amount_owed_back()), None)


class Expense(AuditModel):
    """One estimated (and optionally approved) expense line on a travel request."""

    request = models.ForeignKey(TravelRequest, on_delete=models.CASCADE, related_name='expenses')
    # Not limited to ExpenseCategory: an event can add its own, see Event.expense_categories.
    category = models.CharField(max_length=60)
    description = models.TextField()
    estimated_amount = models.DecimalField(max_digits=10, decimal_places=2)
    estimated_currency = models.CharField(max_length=3, default='EUR')
    approved_amount = models.DecimalField(max_digits=10, decimal_places=2, blank=True, null=True)
    approved_currency = models.CharField(max_length=3, blank=True, null=True)
    actual_amount = models.DecimalField(max_digits=10, decimal_places=2, blank=True, null=True)
    actual_currency = models.CharField(max_length=3, blank=True, null=True)
    # Fixed when the line is approved in a different currency from the one
    # requested: one unit of the approved currency in the requested currency,
    # averaged over the window ending on ``approval_rate_date``.
    approval_rate = models.DecimalField(max_digits=18, decimal_places=8, blank=True, null=True)
    approval_rate_date = models.DateField(blank=True, null=True)

    class Meta:
        ordering = ['id']

    def get_category_display(self):
        labels = dict(ExpenseCategory.choices + OPTIONAL_EXPENSE_CATEGORIES)
        return labels.get(self.category, self.category)

    def __str__(self):
        return f'{self.get_category_display()}: {self.estimated_amount} {self.estimated_currency}'

    def approved_above_request(self):
        """True when more is approved than was asked for. Rates move a little daily, so a converted amount gets 1%."""
        converted = self.approved_in_requested_currency()
        if converted is not None:
            return converted > self.estimated_amount * Decimal('1.01')
        return self.approved_currency == self.estimated_currency and self.approved_amount > self.estimated_amount

    def approved_in_requested_currency(self):
        """The approved amount converted back at the locked rate, or None."""
        if self.approved_amount is None or self.approval_rate is None:
            return None
        if self.approved_currency == self.estimated_currency:
            return None
        return (self.approved_amount * self.approval_rate).quantize(Decimal('0.01'))

    def actual_in_approved_currency(self):
        """
        The actual cost in the approved currency, or None when that needs a person.

        A receipt in the currency that was requested converts back at the rate
        locked at approval, the same rate the requester was shown.
        """
        if self.actual_amount is None or not self.actual_currency:
            return None
        if self.actual_currency == self.approved_currency:
            return self.actual_amount
        if self.approval_rate and self.actual_currency == self.estimated_currency:
            return (self.actual_amount / self.approval_rate).quantize(Decimal('0.01'))
        return None

    def has_currency_mismatch(self):
        """True when the receipt is in a currency no locked rate covers."""
        return self.actual_amount is not None and self.actual_in_approved_currency() is None

    def payable_amount(self):
        """
        What this line is worth at payout: the lesser of approved and actual.

        Someone who is approved 600 and spends 400 is paid 400. Comparing two
        currencies needs a rate and a decision, so in that case the approved
        amount stands and the line is flagged for finance instead.
        """
        if self.approved_amount is None:
            return None
        actual = self.actual_in_approved_currency()
        if actual is None:
            return self.approved_amount
        return min(self.approved_amount, actual)


class ExchangeRate(AuditModel):
    """One day's reference rate: how much of ``currency`` one euro buys."""

    date = models.DateField()
    currency = models.CharField(max_length=3)
    rate = models.DecimalField(max_digits=18, decimal_places=8)
    source = models.CharField(max_length=30, default='ecb')

    class Meta:
        ordering = ['date', 'currency']
        constraints = [
            models.UniqueConstraint(fields=['date', 'currency'], name='unique_daily_rate'),
        ]

    def __str__(self):
        return f'{self.date}: 1 EUR = {self.rate} {self.currency}'


class StateHistory(AuditModel):
    """Audit log entry for each travel request state transition."""

    request = models.ForeignKey(
        TravelRequest,
        on_delete=models.CASCADE,
        related_name='state_history',
    )
    from_state = models.CharField(max_length=30, blank=True, null=True)
    to_state = models.CharField(max_length=30)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    notes = models.TextField(blank=True, null=True)

    class Meta:
        ordering = ['created_at']
        verbose_name_plural = 'state histories'

    def __str__(self):
        return f'#{self.request_id}: {self.from_state} → {self.to_state}'


class Comment(AuditModel):
    """Discussion comment on a travel request.

    Internal notes are for the committee and finance only, never the requester.
    """

    request = models.ForeignKey(TravelRequest, on_delete=models.CASCADE, related_name='comments')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    body = models.TextField()
    internal = models.BooleanField(
        default=False,
        help_text='Only the committee and finance can see this.',
    )

    class Meta:
        ordering = ['created_at']

    def __str__(self):
        return f'Comment on #{self.request_id} by {self.user.username}'


def document_upload_path(instance, filename):
    """
    Storage path for an uploaded request document.

    ``events/{event_id}/{request_id}/{kind}_{random}{ext}``: one folder per event
    so it can be archived and removed as a unit. The stored name is generated, never
    the uploader's; ``Document.original_name`` keeps theirs for downloads.
    """
    ext = os.path.splitext(filename)[1].lower()
    if not re.fullmatch(r'\.[a-z0-9]{1,5}', ext):
        ext = ''
    request = instance.request
    return f'events/{request.event_id}/{request.pk}/{instance.kind}_{uuid.uuid4().hex[:12]}{ext}'


class Document(AuditModel):
    """File attachment (receipt, invoice, or signed form) on a travel request."""

    request = models.ForeignKey(TravelRequest, on_delete=models.CASCADE, related_name='documents')
    kind = models.CharField(max_length=20, choices=DocumentKind.choices)
    file = models.FileField(upload_to=document_upload_path)
    original_name = models.CharField(max_length=255)
    mimetype = models.CharField(max_length=100)
    size = models.PositiveIntegerField()
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    # The expense line this receipt backs, so its actual cost prints beneath it in the agreement.
    expense = models.ForeignKey('Expense', on_delete=models.SET_NULL, null=True, blank=True, related_name='documents')
    # What came with the upload, as ASCII ``label: value`` lines (Total, Currency, Date...). See receipts.parse_pairs.
    label_values = models.TextField(blank=True, default='')

    class Meta:
        ordering = ['-created_at']

    @property
    def viewer_kind(self):
        """``pdf`` or ``image``: how the in-page viewer shows it, from the name's extension."""
        extension = os.path.splitext(self.original_name)[1].lower()
        if extension == '.pdf':
            return 'pdf'
        return 'image' if extension in ('.png', '.jpg', '.jpeg') else ''

    def __str__(self):
        return f'{self.get_kind_display()}: {self.original_name}'


class AgreementSignature(models.Model):
    """
    The record behind a signed agreement PDF: who approved it, when, and the hash of what they saw.

    It goes when the document does, which is how a signature is voided if the costs or receipts change.
    """

    request = models.ForeignKey(TravelRequest, on_delete=models.CASCADE, related_name='agreement_signatures')
    document = models.OneToOneField(Document, on_delete=models.CASCADE, related_name='signature')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='+')
    signed_at = models.DateTimeField()
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    # SHA-256 of the unsigned agreement PDF the requester was shown.
    content_sha256 = models.CharField(max_length=64)
    terms_version = models.CharField(max_length=20)
    consent_text = models.TextField()

    def __str__(self):
        return f'{self.request.reference} signed by {self.user} at {self.signed_at:%Y-%m-%d %H:%M}'


class EventPicture(models.Model):
    """The picture on an event's card: a JPEG made from what was uploaded, never the upload itself."""

    SIZE = (720, 270)

    event = models.OneToOneField(Event, on_delete=models.CASCADE, related_name='picture')
    data = models.BinaryField()
    updated_at = models.DateTimeField(auto_now=True)
