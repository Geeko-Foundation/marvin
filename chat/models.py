import secrets
import uuid
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from marvin.audit import AuditModel


class Room(models.Model):
    """A transient chat room. Closing it stops new messages but keeps the log."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=100)
    # The event whose travellers are choosing where to stay, if this room is for one.
    event = models.ForeignKey(
        'tsp.Event', on_delete=models.PROTECT, null=True, blank=True, related_name='chat_rooms',
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="rooms_created"
    )
    members = models.ManyToManyField(settings.AUTH_USER_MODEL, related_name="chat_rooms")
    # People who chose to stay out, so opening the room again does not add them back.
    opted_out = models.ManyToManyField(settings.AUTH_USER_MODEL, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    @property
    def is_open(self):
        return self.closed_at is None

    def close(self):
        self.closed_at = timezone.now()
        self.save(update_fields=["closed_at"])

    def __str__(self):
        return self.name


class Message(models.Model):
    """Permanent log of every message sent in a room."""

    LEVELS = [("info", "Info"), ("success", "Success"), ("warning", "Warning")]

    room = models.ForeignKey(Room, on_delete=models.PROTECT, related_name="messages")
    # Empty for Marvin's own notices.
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True)
    body = models.TextField(max_length=4000)
    is_system = models.BooleanField(default=False)
    # How a system notice is shown to people already in the room.
    level = models.CharField(max_length=10, choices=LEVELS, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        who = self.sender or "Marvin"
        return f"[{self.created_at:%Y-%m-%d %H:%M}] {who}: {self.body[:50]}"


def new_token():
    return secrets.token_urlsafe(32)


class LodgingStatus(models.TextChoices):
    DRAFT = 'draft', 'Draft'
    SENT = 'sent', 'Email sent'
    HELD = 'held', 'Rooms available'
    COUNTERED = 'countered', 'Available with changes'
    DECLINED = 'declined', 'Not available'
    NO_REPLY = 'no_reply', 'No reply'
    EXPIRED = 'expired', 'Hold expired'


class LodgingInquiry(AuditModel):
    """
    One hotel the organiser asked about, and what it answered.

    The hotel has no account. It answers through a page that only its own
    token opens, or the organiser types the answer in from a plain reply.
    A hold is a courtesy the hotel offers, not a contract, and Marvin books
    nothing: travellers book and pay the hotel themselves.
    """

    # How long a hotel has to answer, and how long before we nudge it once.
    REMINDER_AFTER = timedelta(hours=48)
    GIVE_UP_AFTER = timedelta(hours=96)
    TOKEN_LIFETIME = timedelta(days=14)

    event = models.ForeignKey('tsp.Event', on_delete=models.PROTECT, related_name='lodging_inquiries')
    hotel_name = models.CharField(max_length=200)
    hotel_url = models.URLField(blank=True)
    # The organiser's word that this hotel meets the travel policy. Marvin cannot check it.
    # Only hotels marked here are shown to the travellers, and the group chat needs one.
    meets_policy = models.BooleanField(default=False)
    contact_email = models.EmailField()
    token = models.CharField(max_length=64, unique=True, default=new_token, editable=False)
    status = models.CharField(max_length=12, choices=LodgingStatus.choices, default=LodgingStatus.DRAFT)

    # What we asked for, fixed when the email goes out so a later change to the
    # event or the headcount cannot rewrite what the hotel was told.
    asked_check_in = models.DateField(null=True, blank=True)
    asked_check_out = models.DateField(null=True, blank=True)
    asked_guests = models.PositiveSmallIntegerField(null=True, blank=True)
    # One price the organiser has checked, not a range: the hotel is asked to confirm it.
    asked_rate = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    asked_currency = models.CharField(max_length=3, default='EUR')

    sent_at = models.DateTimeField(null=True, blank=True)
    last_reminder_at = models.DateTimeField(null=True, blank=True)
    responded_at = models.DateTimeField(null=True, blank=True)
    # The page link stops working after this, so an old email cannot change an answer.
    token_expires_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    # The answer.
    nightly_rate_min = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    nightly_rate_max = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    currency = models.CharField(max_length=3, default='EUR')
    rooms_offered = models.PositiveSmallIntegerField(null=True, blank=True)
    hold_until = models.DateTimeField(null=True, blank=True)
    breakfast_included = models.BooleanField(default=False)
    terms = models.TextField(blank=True)
    group_code = models.CharField(max_length=60, blank=True)
    booking_url = models.URLField(blank=True)
    note = models.TextField(blank=True)
    decline_reason = models.CharField(max_length=300, blank=True)
    # Empty when the hotel entered it itself.
    entered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )

    # A small picture taken from the hotel's own page (see chat/thumbnails.py). The
    # bytes live in LodgingThumbnail so listing hotels never loads them.
    has_thumbnail = models.BooleanField(default=False)
    thumbnail_checked_at = models.DateTimeField(null=True, blank=True)

    # So each warning goes into the room once.
    warned_24h = models.BooleanField(default=False)
    warned_6h = models.BooleanField(default=False)
    # How many travellers picked it in a room that has been deleted since. Only the number is kept, so
    # that later events in the same city can see which hotels were popular.
    picks = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ['hotel_name']
        verbose_name_plural = 'lodging inquiries'

    def __str__(self):
        return f'{self.hotel_name} ({self.event})'

    @property
    def has_offer(self):
        return self.status in (LodgingStatus.HELD, LodgingStatus.COUNTERED)

    @property
    def is_closed(self):
        return self.closed_at is not None

    @property
    def token_is_live(self):
        return (
            not self.is_closed
            and self.token_expires_at is not None
            and self.token_expires_at > timezone.now()
        )

    @property
    def hold_remaining(self):
        if not (self.has_offer and self.hold_until):
            return None
        return max(self.hold_until - timezone.now(), timedelta(0))

    @property
    def hold_hours(self):
        remaining = self.hold_remaining
        return None if remaining is None else int(remaining.total_seconds() // 3600)

    @property
    def badge_class(self):
        return {
            LodgingStatus.DRAFT: 'badge-ghost',
            LodgingStatus.SENT: 'badge-warning',
            LodgingStatus.HELD: 'badge-success',
            LodgingStatus.COUNTERED: 'badge-info',
            LodgingStatus.DECLINED: 'badge-error',
            LodgingStatus.NO_REPLY: 'badge-ghost',
            LodgingStatus.EXPIRED: 'badge-error',
        }[self.status]

    @property
    def rate_text(self):
        if self.nightly_rate_min is None:
            return ''
        low = f'{self.nightly_rate_min:.0f}'
        if self.nightly_rate_max and self.nightly_rate_max != self.nightly_rate_min:
            return f'{low}–{self.nightly_rate_max:.0f} {self.currency}'
        return f'{low} {self.currency}'


class LodgingVote(models.Model):
    """One traveller's pick in a room's quick poll. No inquiry means somewhere else."""

    room = models.ForeignKey(Room, on_delete=models.CASCADE, related_name='votes')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='+')
    inquiry = models.ForeignKey(LodgingInquiry, on_delete=models.CASCADE, null=True, blank=True, related_name='votes')
    created_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['room', 'user'], name='one_vote_per_room_user')]


class LodgingThumbnail(models.Model):
    """The picture itself: a 200x120 JPEG that the page shows at 100x60."""

    inquiry = models.OneToOneField(LodgingInquiry, on_delete=models.CASCADE, related_name='thumbnail')
    data = models.BinaryField()
    updated_at = models.DateTimeField(auto_now=True)
