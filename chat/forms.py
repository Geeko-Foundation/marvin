from datetime import timedelta
from decimal import Decimal

from django import forms
from django.utils import timezone

from .models import LodgingInquiry

MAX_RATE = Decimal('10000')


class HotelForm(forms.ModelForm):
    """What the organiser knows about a hotel and what to ask it."""

    class Meta:
        model = LodgingInquiry
        fields = ['hotel_name', 'hotel_url', 'contact_email', 'asked_check_in', 'asked_check_out',
                  'asked_guests', 'asked_rate', 'asked_currency', 'meets_policy']
        labels = {
            'hotel_name': 'Hotel',
            'hotel_url': 'Website',
            'contact_email': 'Reservations email',
            'asked_check_in': 'Check-in',
            'asked_check_out': 'Check-out',
            'asked_guests': 'Guests',
            'asked_rate': 'Price per night you checked',
            'asked_currency': 'Currency',
            'meets_policy': 'This hotel meets the travel policy',
        }
        widgets = {
            'asked_check_in': forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
            'asked_check_out': forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
        }

    def clean(self):
        data = super().clean()
        start, end = data.get('asked_check_in'), data.get('asked_check_out')
        if start and end and end <= start:
            self.add_error('asked_check_out', 'Check-out must be after check-in.')
        rate = data.get('asked_rate')
        if rate is not None and not 0 < rate <= MAX_RATE:
            self.add_error('asked_rate', 'Enter a price per night above 0.')
        if data.get('asked_currency'):
            data['asked_currency'] = data['asked_currency'].upper()
        return data

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ('asked_check_in', 'asked_check_out', 'asked_guests', 'asked_rate'):
            self.fields[name].required = True
        for name, field in self.fields.items():
            css = 'checkbox' if name == 'meets_policy' else 'input input-bordered w-full'
            field.widget.attrs.setdefault('class', css)


class OfferForm(forms.Form):
    """A hotel's answer. Used by the hotel's own page and by the organiser typing one in."""

    nightly_rate_min = forms.DecimalField(label='Rate per night', min_value=Decimal('0.01'), max_value=MAX_RATE, decimal_places=2)
    nightly_rate_max = forms.DecimalField(
        label='Up to (if rooms vary)', required=False, min_value=Decimal('0.01'), max_value=MAX_RATE, decimal_places=2,
    )
    currency = forms.CharField(label='Currency', max_length=3, min_length=3)
    rooms_offered = forms.IntegerField(label='Rooms you can hold', min_value=1, max_value=500)
    hold_until = forms.DateTimeField(
        label='Hold the rooms until (UTC)',
        widget=forms.DateTimeInput(attrs={'type': 'datetime-local'}, format='%Y-%m-%dT%H:%M'),
        input_formats=['%Y-%m-%dT%H:%M', '%Y-%m-%d %H:%M'],
    )
    breakfast_included = forms.BooleanField(label='Breakfast included', required=False)
    terms = forms.CharField(label='Cancellation terms', required=False, max_length=1000, widget=forms.Textarea(attrs={'rows': 3}))
    group_code = forms.CharField(label='Group or booking code', required=False, max_length=60)
    booking_url = forms.URLField(label='Where to book', required=False)
    note = forms.CharField(label='Anything else', required=False, max_length=1000, widget=forms.Textarea(attrs={'rows': 3}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            if name == 'breakfast_included':
                field.widget.attrs.setdefault('class', 'checkbox')
            elif isinstance(field.widget, forms.Textarea):
                field.widget.attrs.setdefault('class', 'textarea textarea-bordered w-full')
            else:
                field.widget.attrs.setdefault('class', 'input input-bordered w-full')

    def clean_currency(self):
        return self.cleaned_data['currency'].upper()

    def clean_hold_until(self):
        value = self.cleaned_data['hold_until']
        if value <= timezone.now():
            raise forms.ValidationError('This time has already passed.')
        if value > timezone.now() + timedelta(days=60):
            raise forms.ValidationError('A hold is for a few days. Pick a date within 60 days.')
        return value

    def clean(self):
        data = super().clean()
        low, high = data.get('nightly_rate_min'), data.get('nightly_rate_max')
        if low is not None and high is not None and high < low:
            self.add_error('nightly_rate_max', 'This cannot be below the first rate.')
        return data


class DeclineForm(forms.Form):
    reason = forms.CharField(label='Reason (optional)', required=False, max_length=300,
                             widget=forms.TextInput(attrs={'class': 'input input-bordered w-full'}))
