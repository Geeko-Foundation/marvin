from django.contrib.admin.views.decorators import staff_member_required
from django.shortcuts import render

from . import services
from .forms import SearchForm


@staff_member_required  # every search costs money, and this is an experiment
def search(request):
    form = SearchForm(request.POST or None)
    hotels = error = None
    if request.method == 'POST' and form.is_valid():
        try:
            hotels = services.search(**form.cleaned_data)
        except services.SearchError as exc:
            error = str(exc)
    return render(request, 'lodging/search.html', {'form': form, 'hotels': hotels, 'error': error})
