from django import forms
from django.utils import timezone


class SearchForm(forms.Form):
    city = forms.CharField(max_length=100)
    check_in = forms.DateField(widget=forms.DateInput(attrs={'type': 'date'}))
    check_out = forms.DateField(widget=forms.DateInput(attrs={'type': 'date'}))
    adults = forms.IntegerField(min_value=1, max_value=30, initial=1)

    def clean(self):
        data = super().clean()
        check_in, check_out = data.get('check_in'), data.get('check_out')
        if check_in and check_in < timezone.localdate():
            self.add_error('check_in', 'Choose today or later.')
        if check_in and check_out and check_out <= check_in:
            self.add_error('check_out', 'Choose a date after check-in.')
        return data
