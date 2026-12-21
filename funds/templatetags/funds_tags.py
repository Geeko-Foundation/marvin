from django import template

from funds import services
from profile.groups import GROUP_FINANCE, GROUP_TSP, user_in_any_group

register = template.Library()


@register.inclusion_tag('funds/_setup_warnings.html', takes_context=True)
def funds_setup_warnings(context):
    """Warning toasts for finance when the funds setup is incomplete (a missing main account)."""
    request = context.get('request')
    if not request or not user_in_any_group(request.user, GROUP_FINANCE):
        return {'warnings': []}
    return {'warnings': services.main_account_gaps()}


@register.inclusion_tag('funds/_event_summary.html', takes_context=True)
def event_funds(context, event):
    """
    A small funds block for an event card: what its event account holds, and a link to its funds page.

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
