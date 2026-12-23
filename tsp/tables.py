"""django-tables2 tables for the global search page."""

import django_tables2 as tables
from django.contrib.auth.models import User
from django.urls import reverse
from django.utils.formats import date_format
from django.utils.html import format_html, mark_safe

from tsp.models import Event


class EventTable(tables.Table):
    """Search results table for events with status badges and apply links."""

    name = tables.Column(verbose_name='Event')
    location = tables.Column()
    start_date = tables.DateColumn(format='Y-m-d')
    end_date = tables.DateColumn(format='Y-m-d')
    status = tables.Column(empty_values=(), orderable=False, verbose_name='Status')
    actions = tables.Column(empty_values=(), orderable=False, verbose_name='')

    class Meta:
        model = Event
        fields = ('name', 'location', 'start_date', 'end_date')
        sequence = ('name', 'location', 'start_date', 'end_date', 'status', 'actions')
        attrs = {
            'class': 'table table-zebra w-full',
            'thead': {'class': ''},
        }
        empty_text = 'No events match your search.'
        order_by = '-start_date'

    def render_status(self, record):
        """Render Past / Open / Closed badge based on dates and ``accepting_requests``."""
        if record.is_past:
            return mark_safe('<span class="badge badge-neutral badge-sm">Past</span>')
        if record.accepting_requests:
            return mark_safe('<span class="badge badge-success badge-sm">Open</span>')
        return mark_safe('<span class="badge badge-warning badge-sm">Closed</span>')

    def render_actions(self, record):
        """Link to create a travel request pre-filled with this event, when open."""
        if record.is_past or not record.accepting_requests:
            return '-'
        url = reverse('request_create') + f'?event={record.pk}'
        return format_html('<a href="{}" class="link link-primary text-sm">Apply</a>', url)


class UserTable(tables.Table):
    """Staff-only search results table for Django users and profiles."""

    # The username is the email, so the name leads and links to the account.
    full_name = tables.Column(empty_values=(), order_by=('first_name', 'last_name'), verbose_name='Name',
                              linkify={'viewname': 'admin:auth_user_change', 'args': [tables.A('pk')]})
    email = tables.EmailColumn()
    groups = tables.Column(empty_values=(), orderable=False)
    country = tables.Column(empty_values=(), orderable=False)
    staff = tables.Column(empty_values=(), orderable=False, verbose_name='Admin')

    class Meta:
        model = User
        # Listing fields explicitly; without it every User column is shown,
        # the password hash included.
        fields = ('email',)
        sequence = ('full_name', 'email', 'groups', 'country', 'staff')
        attrs = {
            'class': 'table table-zebra w-full',
        }
        empty_text = 'No users match your search.'
        order_by = 'email'

    def render_full_name(self, record):
        """The person's name, or their email when no name was given."""
        return record.get_full_name() or record.email or record.username

    def render_groups(self, record):
        """Comma-separated Marvin group names."""
        names = [g.name for g in record.groups.all()]
        return ', '.join(names) if names else '-'

    def render_country(self, record):
        """Country from the linked ``UserProfile``, if set."""
        profile = getattr(record, 'profile', None)
        return profile.country if profile and profile.country else '-'

    def render_staff(self, record):
        """Badge for superuser or staff status."""
        if record.is_superuser:
            return mark_safe('<span class="badge badge-primary badge-sm">Superuser</span>')
        if record.is_staff:
            return mark_safe('<span class="badge badge-secondary badge-sm">Staff</span>')
        return '-'


class RequestTable(tables.Table):
    """The request list. ``reason`` and ``user`` are dropped for a person's own requests."""

    reference = tables.Column(empty_values=(), order_by=('request_type', 'number'), verbose_name='Request')
    user = tables.Column(order_by=('user__first_name', 'user__last_name'), verbose_name='Requester')
    event = tables.Column(order_by=('event__name',))
    state = tables.Column(verbose_name='Status')
    updated_at = tables.Column(verbose_name='Updated')
    reason = tables.Column(verbose_name='Your role')

    class Meta:
        attrs = {'class': 'table table-zebra w-full'}
        sequence = ('reference', 'user', 'event', 'state', 'reason', 'updated_at')
        order_by = '-updated_at'
        empty_text = 'Nothing here.'

    def render_reference(self, record):
        return format_html('<a href="{}" class="link link-primary font-medium">{}</a>',
                           reverse('request_detail', args=[record.pk]), record.reference)

    def render_user(self, record):
        return record.user.get_full_name() or record.user.email

    def render_state(self, record):
        from tsp.templatetags.tsp_tags import state_badge
        return format_html('<span class="badge {} badge-sm whitespace-nowrap">{}</span>',
                           state_badge(record.state), record.get_state_display())

    def render_updated_at(self, value):
        return format_html('<time datetime="{}">{}</time>', value.isoformat(), date_format(value, 'j M Y'))

    def render_reason(self, value):
        from tsp.services.request_access import REASON_LABELS
        return format_html('<span class="badge badge-outline badge-sm">{}</span>', REASON_LABELS[value])
