from django import template

from funds import services
from profile.groups import GROUP_FINANCE, GROUP_TSP, user_in_any_group

register = template.Library()


@register.inclusion_tag('funds/_event_summary.html', takes_context=True)
def event_funds(context, event):
    """
    A small funds block for an event card: what its jar holds, and a link to its funds page.

    Shown only to finance and the committee, so a host template can include it without
    checking roles itself.
    """
    request = context.get('request')
    allowed = bool(request) and user_in_any_group(request.user, GROUP_FINANCE, GROUP_TSP)
    if not allowed:
        return {'allowed': False}
    account, balance = services.event_balance(event)
    return {
        'allowed': True, 'account': account, 'balance': balance,
        'app_label': event._meta.app_label, 'model': event._meta.model_name, 'pk': event.pk,
    }
