from django.conf import settings
from django.db import models
from django.utils import timezone

from marvin.audit import AuditModel


class BankingMethod(models.TextChoices):
    """Supported payout rail identifiers stored on ``UserProfile``."""

    IBAN = 'iban', 'International (IBAN)'
    US_BANK = 'us_bank', 'United States'
    INDIA_IFSC = 'india_ifsc', 'India (IFSC)'
    AUSTRALIA = 'australia', 'Australia (BSB)'
    BRAZIL = 'brazil', 'Brazil (CPF)'
    INDONESIA = 'indonesia', 'Indonesia'
    JAPAN = 'japan', 'Japan'


# What someone can switch off, by what happened, and who can receive it.
# Anything not listed, such as a payment coming back, is always sent.
NOTIFICATION_KINDS = [
    ('submitted', 'A request is submitted for review', {'tsp', 'organiser'}),
    ('approved', 'My request is approved', {'requester'}),
    ('rejected', 'My request is rejected', {'requester'}),
    ('accepted', 'A request is accepted', {'tsp'}),
    ('submitted_for_payment', 'A request is ready for payment', {'finance'}),
    ('paid', 'My request is paid', {'requester'}),
    ('cancelled', 'A request is cancelled', {'requester', 'tsp'}),
    ('comment', 'A new comment', {'requester', 'tsp'}),
    ('internal_note', 'A new internal note', {'tsp', 'finance', 'organiser'}),
]


def muted(user, kind):
    """True when ``user`` has switched off notifications of ``kind``."""
    return bool(kind) and kind in getattr(getattr(user, 'profile', None), 'muted_notifications', [])


class UserProfile(AuditModel):
    """Extended user record: contact info, role flags, Wise recipient, and push prefs."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='profile',
    )
    phone = models.CharField(max_length=50, blank=True)
    # When the picture in Avatar was last set; empty means no picture. Also busts browser caches.
    avatar_at = models.DateTimeField(null=True, blank=True, editable=False)
    address_line = models.CharField(max_length=200, blank=True)
    city = models.CharField(max_length=100, blank=True)
    state = models.CharField(max_length=100, blank=True)
    country = models.CharField(max_length=100, blank=True)
    postal_code = models.CharField(max_length=20, blank=True)
    profile_completed_at = models.DateTimeField(blank=True, null=True)
    muted_notifications = models.JSONField(default=list, blank=True)
    banking_method = models.CharField(
        max_length=20,
        choices=BankingMethod.choices,
        blank=True,
        null=True,
    )
    banking_currency = models.CharField(max_length=3, default='EUR')
    wise_account_id = models.PositiveIntegerField(blank=True, null=True)
    wise_recipient_verified_at = models.DateTimeField(blank=True, null=True)
    # Set while they wait for finance to delete this account, so that they can enter another one.
    payout_change_requested_at = models.DateTimeField(blank=True, null=True)
    # The terms version this person last agreed to, and when. Empty until they have.
    terms_version = models.CharField(max_length=20, blank=True)
    terms_accepted_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        db_table = 'tsp_userprofile'
        ordering = ['user__username']
        permissions = [
            ('submit_travel_requests', 'Can submit travel requests'),
            ('review_travel_requests', 'Can review and approve travel requests'),
            ('manage_events', 'Can manage TSP events'),
            ('view_reports', 'Can view TSP reports'),
            ('process_payments', 'Can process reimbursements'),
        ]

    def __str__(self):
        """Short label for admin lists and debugging."""
        return f'{self.user.get_full_name() or self.user.username} ({self.role_label})'

    @property
    def role_label(self):
        """Comma-separated Django group names, or ``User`` when unassigned."""
        names = list(self.user.groups.order_by('name').values_list('name', flat=True))
        return ', '.join(names) if names else 'User'

    @property
    def group_badge_class(self):
        """Tailwind/DaisyUI badge CSS class for the user's primary committee role."""
        if self.is_tsp:
            return 'badge-primary'
        if self.is_finance:
            return 'badge-secondary'
        return 'badge-accent'

    @property
    def is_requester(self) -> bool:
        """True when the user belongs to the Requester group."""
        from profile.groups import GROUP_REQUESTER, user_in_group
        return user_in_group(self.user, GROUP_REQUESTER)

    @property
    def is_tsp(self) -> bool:
        """True when the user belongs to the TSP Committee group."""
        from profile.groups import GROUP_TSP, user_in_group
        return user_in_group(self.user, GROUP_TSP)

    @property
    def is_finance(self) -> bool:
        """True when the user belongs to the Finance group."""
        from profile.groups import GROUP_FINANCE, user_in_group
        return user_in_group(self.user, GROUP_FINANCE)

    @property
    def is_committee(self) -> bool:
        """True when the user is TSP or Finance staff (not a plain requester)."""
        return self.is_tsp or self.is_finance

    @property
    def requires_wise_banking(self) -> bool:
        """Requestors (except staff/superuser) must complete Wise recipient verification."""
        if not (settings.USE_WISE and self.is_requester):
            return False
        return not (self.user.is_staff or self.user.is_superuser)

    @property
    def can_skip_banking(self) -> bool:
        """Any requestor may skip bank details at sign-up; they are asked for when a request is raised."""
        return settings.USE_WISE and self.is_requester

    def is_profile_complete(self) -> bool:
        """True when the name, email and country are filled in. The address is asked for with the bank details."""
        return all([self.user.first_name, self.user.email, self.country])

    def is_wise_recipient_ready(self) -> bool:
        """True when a verified Wise account ID is linked on the profile."""
        return bool(self.wise_account_id and self.wise_recipient_verified_at)

    def has_had_payout_account(self) -> bool:
        """
        True once a payout account has been set up, even if Wise has since dropped it.

        The method is only written when an account is set up and is kept when a
        stale one is cleared, so replacing a cleared account still counts as a change.
        """
        return bool(self.wise_account_id or self.banking_method)

    def needs_onboarding(self) -> bool:
        """True when a requestor still owes profile or Wise banking setup."""
        if not self.is_requester:
            return False
        if not self.is_profile_complete():
            return True
        if self.requires_wise_banking and not self.is_wise_recipient_ready():
            return True
        return False

    def onboarding_step(self) -> str | None:
        """
        Return the next onboarding step key, or ``None`` when complete.

        Steps: ``signup_profile`` → ``signup_banking``.
        """
        if not self.is_requester:
            return None
        if not self.is_profile_complete():
            return 'signup_profile'
        if self.requires_wise_banking and not self.is_wise_recipient_ready():
            return 'signup_banking'
        return None

    def has_accepted_terms(self) -> bool:
        """True when they have agreed to the version of the terms now in force."""
        return self.terms_version == settings.TERMS_VERSION

    def accept_terms(self) -> None:
        """Record that they agreed to the current terms, now."""
        self.terms_version = settings.TERMS_VERSION
        self.terms_accepted_at = timezone.now()
        self.save(update_fields=['terms_version', 'terms_accepted_at'])

    def banking_summary(self) -> str:
        """Human-readable Wise recipient summary for templates and status checks."""
        if not self.wise_account_id:
            return 'Not configured'
        method_label = self.get_banking_method_display() if self.banking_method else 'Bank'
        return f'Wise recipient #{self.wise_account_id} ({self.banking_currency} · {method_label})'


# Kept in its own module; imported here so Django picks up the model.
from profile.audit_log import AuditLogEntry, record  # noqa: E402,F401


class Avatar(models.Model):
    """A person's picture: a square JPEG made from what they uploaded, never the upload itself."""

    SIZE = (128, 128)

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='avatar')
    data = models.BinaryField()
    updated_at = models.DateTimeField(auto_now=True)
