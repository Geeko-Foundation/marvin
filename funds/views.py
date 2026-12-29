"""Read-only screens for finance and the committee. Nothing here moves money."""

from collections import defaultdict
from decimal import Decimal
from functools import wraps

from django.conf import settings
from django.contrib.auth.decorators import login_required as django_login_required
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied
from django.db.models import Prefetch, Sum
from django.contrib import messages
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from funds.models import (
    AccountKind, Direction, EntryStatus, FundAccount, InboundAssignment, LedgerEntry,
    BalanceEvent, PoolWaiting, ReconciliationLine, ReconciliationRun,
)
from funds import budget, lifecycle, matching, pool as pool_module, reconcile, registry, services, setup as setup_module
from decimal import InvalidOperation
from django.views.decorators.http import require_POST
from profile.audit_log import record as audit
from profile.groups import GROUP_FINANCE, GROUP_TSP, user_in_any_group

login_required = django_login_required(login_url=settings.APP_LOGIN_URL)

# Currencies that can take inbound payments, and slots per currency (see the todo document).
INBOUND_CURRENCIES = getattr(settings, 'FUNDS_INBOUND_CURRENCIES', ('EUR', 'GBP', 'USD'))
POOL_SLOTS = getattr(settings, 'FUNDS_POOL_SLOTS', 10)
# How long held money may wait, and when to start warning. Days.
SUSPENSE_LIMIT_DAYS = getattr(settings, 'FUNDS_WINDOW_DAYS', 45)
SUSPENSE_WARN_DAYS = getattr(settings, 'FUNDS_SUSPENSE_WARN_DAYS', 21)
SUSPENSE_ALERT_DAYS = SUSPENSE_LIMIT_DAYS - 7


def funds_required(view_func):
    """Login plus Finance or TSP Committee membership; anyone else gets a 403."""
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if not user_in_any_group(request.user, GROUP_FINANCE, GROUP_TSP):
            raise PermissionDenied
        # Every tab shows how many payments are held, so count them once per visit.
        request.funds_held_count = _held_entries().count()
        request.funds_is_finance = _is_finance(request.user)
        return view_func(request, *args, **kwargs)
    return login_required(wrapper)


def _held_entries():
    """Money received and not yet matched to an event, wherever the provider holds it."""
    return (
        LedgerEntry.objects
        .filter(direction=Direction.IN, status=EntryStatus.HELD)
        .filter(reversals__isnull=True)
        .select_related('account')
        .order_by('occurred_at')
    )


def _per_currency(pairs):
    """Sum (currency, amount) pairs without ever adding across currencies."""
    totals = defaultdict(Decimal)
    for currency, amount in pairs:
        totals[currency] += amount
    return sorted(totals.items())


@funds_required
def overview(request):
    accounts = list(
        FundAccount.objects.filter(kind=AccountKind.EVENT).order_by('-is_active', 'label').prefetch_related('owner'),
    )
    for account in accounts:
        rows = {d: 0 for d in Direction.values}
        for direction, total in account.entries.values_list('direction').annotate(
            total=Sum('amount'),
        ):
            rows[direction] = total
        account.money_in = rows[Direction.IN]
        account.money_out = rows[Direction.OUT]
        account.current = account.money_in - account.money_out
        account.budget = _position(account)

    held = list(_held_entries())
    main = [a for a in FundAccount.objects.filter(kind=AccountKind.MAIN) if a.is_active]
    latest_run = ReconciliationRun.objects.prefetch_related('lines').first()

    return render(request, 'funds/overview.html', {
        'accounts': accounts,
        'open_accounts': [a for a in accounts if a.is_active],
        'main_totals': _per_currency((a.currency, a.balance) for a in main),
        'jar_totals': _per_currency((a.currency, a.current) for a in accounts if a.is_active),
        'held_count': len(held),
        'held_totals': _per_currency((e.currency, e.amount) for e in held),
        'oldest_held_days': (timezone.now() - held[0].occurred_at).days if held else None,
        'suspense_limit_days': SUSPENSE_LIMIT_DAYS,
        'latest_run': latest_run,
    })


@funds_required
def account_detail(request, pk):
    account = get_object_or_404(FundAccount, pk=pk)
    entries = list(
        account.entries.select_related('reversal_of')
        .prefetch_related('reversals').order_by('-occurred_at', '-pk')
    )
    for entry in entries:
        entry.reversed = bool(entry.reversals.all())
    totals = {d: sum((e.amount for e in entries if e.direction == d), Decimal('0')) for d in Direction.values}
    return render(request, 'funds/account.html', {
        'account': account,
        'entries': entries,
        'money_in': totals[Direction.IN],
        'money_out': totals[Direction.OUT],
        'balance': totals[Direction.IN] - totals[Direction.OUT],
        'assignments': account.assignments.all()[:5],
        'donor_reference': _donor_reference(account),
        'donation_accounts': _donation_accounts(account),
        'can_act': _is_finance(request.user) and account.kind == AccountKind.EVENT and account.is_active,
        'can_move': _can_move(account),
        'budget': _position(account),
    })


@funds_required
def for_owner(request, app_label, model, pk):
    """An event's funds page, found from the host's own model, so hosts can link here by name."""
    try:
        owner = ContentType.objects.get_by_natural_key(app_label, model).get_object_for_this_type(pk=pk)
    except ObjectDoesNotExist:
        raise Http404
    account = services.event_account(owner)
    if account:
        return redirect('funds:account', pk=account.pk)
    can_setup = _is_finance(request.user) and any(
        (i['app_label'], i['model'], i['owner'].pk) == (app_label, model, pk) for i in _setup_events())
    return render(request, 'funds/no_account.html', {
        'owner': owner, 'app_label': app_label, 'model': model, 'can_act': can_setup,
        'currency': getattr(owner, 'budget_currency', ''),
    })


@funds_required
def suspense(request):
    now = timezone.now()
    rows = []
    for entry in _held_entries():
        age = (now - entry.occurred_at).days
        if age >= SUSPENSE_ALERT_DAYS:
            level = 'error'
        elif age >= SUSPENSE_WARN_DAYS:
            level = 'warning'
        else:
            level = 'ghost'
        rows.append({'entry': entry, 'age': age, 'level': level})
    return render(request, 'funds/suspense.html', {
        'rows': rows,
        'warn_days': SUSPENSE_WARN_DAYS,
        'alert_days': SUSPENSE_ALERT_DAYS,
    })


def _donor_reference(account):
    """What a donor writes so a payment finds this event's account; blank where it makes no sense."""
    if account.kind != AccountKind.EVENT or not account.is_active or account.owner is None:
        return ''
    try:
        return matching.reference_for(account.owner)
    except ValueError:
        return ''


def _donation_accounts(account):
    """Pool accounts assigned to this event from now on, with the details donors pay into."""
    if account.kind != AccountKind.EVENT or account.owner_id is None:
        return []
    return list(
        InboundAssignment.objects.filter(
            owner_type_id=account.owner_type_id, owner_id=account.owner_id, valid_until__gte=timezone.now(),
        ).select_related('account')
    )


def _slot_state(account, now):
    """Return (state, assignment) for a pool account: free, used, quarantine or holding."""
    return pool_module.slot_state(account, now)


@funds_required
def pool(request):
    now = timezone.now()
    pool_accounts = FundAccount.objects.filter(kind=AccountKind.POOL, is_active=True).prefetch_related(
        Prefetch('assignments', queryset=InboundAssignment.objects.order_by('-valid_from')),
    )
    by_currency = defaultdict(list)
    for account in pool_accounts:
        by_currency[account.currency].append(account)

    sections = []
    for currency in INBOUND_CURRENCIES:
        if not by_currency.get(currency):
            continue   # no pool in this currency yet, so there is nothing to show
        slots = []
        for account in sorted(by_currency.get(currency, []), key=lambda a: a.label):
            state, assignment = _slot_state(account, now)
            slots.append({'account': account, 'state': state, 'assignment': assignment})
        counts = {s: sum(1 for slot in slots if slot['state'] == s) for s in ('used', 'quarantine', 'holding', 'free')}
        # Slots that do not exist yet are created only when events overlap and none is free.
        placeholders = max(POOL_SLOTS - len(slots), 0)
        counts['free'] += placeholders
        sections.append({
            'currency': currency, 'slots': slots, 'counts': counts,
            'placeholders': range(len(slots) + 1, len(slots) + 1 + placeholders),
        })
    return render(request, 'funds/pool.html', {
        'sections': sections, 'pool_slots': POOL_SLOTS, 'waiting': PoolWaiting.objects.all(),
        'can_act': _is_finance(request.user),
    })


@funds_required
def reconciliation(request):
    runs = list(ReconciliationRun.objects.prefetch_related('lines__account')[:20])
    selected = None
    wanted = request.GET.get('run')
    if wanted and wanted.isdigit():
        selected = next((r for r in runs if r.pk == int(wanted)), None)
    selected = selected or (runs[0] if runs else None)
    if selected:
        for line in selected.lines.all():
            line.state = reconcile.line_state(line)
    return render(request, 'funds/reconciliation.html', {
        'runs': runs, 'selected': selected, 'can_act': _is_finance(request.user),
        'events': BalanceEvent.objects.select_related('account')[:25],
        'events_total': BalanceEvent.objects.count(),
    })



# ---- lifecycle actions: finance only, POST only --------------------------------------------

def _is_finance(user):
    return user_in_any_group(user, GROUP_FINANCE)


def _creating_providers():
    return [p for p in registry.get_all_providers() if p.can('create_accounts')]


def _can_move(account):
    """False when the provider cannot move money, so the form asks to confirm it was done by hand."""
    provider = registry.get_provider(account.provider)
    return bool(provider and provider.can('move'))


def finance_required(view_func):
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if not _is_finance(request.user):
            raise PermissionDenied
        return view_func(request, *args, **kwargs)
    return login_required(wrapper)


def _owner(app_label, model, pk):
    try:
        return ContentType.objects.get_by_natural_key(app_label, model).get_object_for_this_type(pk=pk)
    except ObjectDoesNotExist:
        raise Http404


def _position(account):
    try:
        return budget.position(account)
    except Exception:
        return None   # a budget we cannot read is simply not shown


def _over_budget_warning(request, account, amount) -> str:
    """Words to show finance instead of funding, unless they ticked that they mean it. '' to go ahead."""
    try:
        text = budget.fund_warning(account, amount) if amount > 0 else ''
    except Exception:
        return ''     # a budget we cannot read must never stop finance funding
    if not text:
        return ''
    if request.POST.get('over_budget_ok'):
        audit('funds.funded_over_budget', user=request.user, target=account.label, detail=text)
        return ''
    return text + ' Tick "Fund even though it is over budget" and send it again if you mean to.'


def _opened_text(account) -> str:
    if getattr(account, 'reused', False):
        return f'{account.label} already existed at the provider, so it is being used. No second one was made.'
    return f'Opened {account.label}.'


@finance_required
@require_POST
def open_account(request, app_label, model, pk):
    owner = _owner(app_label, model, pk)
    currency = (request.POST.get('currency') or '').strip().upper()
    try:
        if len(currency) != 3:
            raise lifecycle.LifecycleError('Enter a three-letter currency.')
        account = lifecycle.open_account(owner, provider_id=request.POST.get('provider', ''), currency=currency)
    except lifecycle.LifecycleError as exc:
        messages.error(request, str(exc))
        return redirect('funds:owner', app_label, model, pk)
    audit('funds.account_opened', user=request.user, target=f'{app_label}.{model} {pk}', detail=account.label)
    messages.success(request, _opened_text(account))
    return redirect('funds:account', pk=account.pk)


def _typed_amount(request):
    """The amount typed in. A comma is refused, since 12,50 and 1,250 mean different things to different people."""
    amount = Decimal((request.POST.get('amount') or '').strip())
    if not amount.is_finite():
        raise InvalidOperation
    return amount


@finance_required
@require_POST
def fund(request, pk):
    account = get_object_or_404(FundAccount, pk=pk, kind=AccountKind.EVENT)
    try:
        amount = _typed_amount(request)
    except InvalidOperation:
        messages.error(request, 'Enter the amount as a number without commas, such as 1250.50.')
        return redirect('funds:account', pk=pk)
    warning = _over_budget_warning(request, account, amount)
    if warning:
        messages.warning(request, warning)
        return redirect('funds:account', pk=pk)
    try:
        lifecycle.fund_account(account, amount, moved_by_hand=bool(request.POST.get('moved_by_hand')),
                               movement_id=request.POST.get('movement_id', ''))
    except lifecycle.LifecycleError as exc:
        messages.error(request, str(exc))
    else:
        audit('funds.account_funded', user=request.user, target=account.label, detail=f'{amount} {account.currency}')
        messages.success(request, f'Moved {amount} {account.currency} into {account.label}.')
    return redirect('funds:account', pk=pk)


@finance_required
@require_POST
def close(request, pk):
    account = get_object_or_404(FundAccount, pk=pk, kind=AccountKind.EVENT)
    try:
        swept = lifecycle.close_account(account, moved_by_hand=bool(request.POST.get('moved_by_hand')),
                                        movement_id=request.POST.get('movement_id', ''))
    except lifecycle.LifecycleError as exc:
        messages.error(request, str(exc))
    else:
        audit('funds.account_closed', user=request.user, target=account.label, detail=f'swept {swept} {account.currency}')
        messages.success(request, f'Closed {account.label}; swept back {swept} {account.currency}.' + (
            ' If it has bank details, do not delete it at the provider: add it to the Funding Pools for the next event.'
            if _can_move(account) else ''))
    return redirect('funds:account', pk=pk)


@funds_required
def main_accounts(request):
    """Where finance chooses which provider balance is the main account. Anyone with access may look."""
    sections = []
    for provider in registry.get_all_providers():
        if not (provider.can('move') and provider.can('create_accounts')):
            continue
        section = {
            'provider': provider, 'candidates': [], 'error': '',
            'mains': FundAccount.objects.filter(kind=AccountKind.MAIN, provider=provider.provider_id, is_active=True),
        }
        if _is_finance(request.user):
            try:
                section['candidates'] = lifecycle.main_candidates(provider.provider_id)
            except lifecycle.LifecycleError as exc:
                section['error'] = str(exc)
        sections.append(section)
    return render(request, 'funds/main_accounts.html', {'sections': sections, 'can_act': _is_finance(request.user)})


@finance_required
@require_POST
def set_main(request):
    try:
        account = lifecycle.set_main_account(request.POST.get('provider', ''), request.POST.get('external_id', ''))
    except lifecycle.LifecycleError as exc:
        messages.error(request, str(exc))
    else:
        audit('funds.main_account_set', user=request.user, target=account.label, detail=f'{account.provider} {account.external_id}')
        messages.success(request, f'{account.label} is now the main account.')
    return redirect('funds:main_accounts')


def _inbound_events():
    """Events the host says may take donations, that already have an open account to sweep into."""
    path = getattr(settings, 'FUNDS_INBOUND_EVENTS', '')
    if not path:
        return []
    from django.utils.module_loading import import_string
    choices = []
    for item in import_string(path)():
        owner = item['owner']
        if lifecycle.open_account_for(owner) is None:
            continue
        meta = owner._meta
        choices.append({
            'key': f'{meta.app_label}.{meta.model_name}:{owner.pk}', 'owner': owner,
            'end': item.get('end'), 'currency': (item.get('currency') or '').upper(),
        })
    return choices


def _day_end(day):
    from datetime import datetime, time, timezone as dt_timezone
    return datetime.combine(day, time(23, 59, 59), tzinfo=dt_timezone.utc)


@finance_required
def pool_create(request):
    """Create an inbound funding pool for an event: pick the event and its dates, then assign an account."""
    from datetime import date
    choices = _inbound_events()
    allowed = pool_module.currencies()
    if request.method == 'POST':
        chosen = next((c for c in choices if c['key'] == request.POST.get('event')), None)
        currency = (request.POST.get('currency') or '').upper()
        try:
            if chosen is None:
                raise pool_module.PoolError('Choose an event from the list.')
            if currency not in allowed:
                raise pool_module.PoolError(f'Choose one of {", ".join(allowed)}.')
            try:
                end = date.fromisoformat(request.POST.get('end') or '')
                start = date.fromisoformat(request.POST['start']) if request.POST.get('start') else None
            except ValueError:
                raise pool_module.PoolError('Enter the dates as year-month-day.') from None
            result = pool_module.assign(
                chosen['owner'], currency, valid_until=_day_end(end),
                valid_from=_day_end(start).replace(hour=0, minute=0, second=0) if start else None,
            )
        except pool_module.PoolError as exc:
            messages.error(request, str(exc))
        else:
            audit('funds.pool_created', user=request.user, target=str(chosen['owner']), detail=currency)
            if isinstance(result, InboundAssignment):
                messages.success(request, f'{result.owner_label} now has {result.account.label} until {end:%-d %b %Y}.')
            else:
                messages.warning(request, f'Every {currency} account is taken, so {result.owner_label} is waiting for one.')
            return redirect('funds:pool')
    return render(request, 'funds/pool_create.html', {
        'choices': choices, 'currencies': allowed, 'enabled': getattr(settings, 'FUNDS_INBOUND_ENABLED', False),
        'posted': request.POST or {'event': request.GET.get('event', '')},
    })


@finance_required
def pool_add(request):
    """Put an account that already has payment details, such as a finished event's, into the pool."""
    if request.method == 'POST':
        try:
            slot, renamed = pool_module.add(request.POST.get('external_id', ''))
        except pool_module.PoolError as exc:
            messages.error(request, str(exc))
            return redirect('funds:pool_add')
        audit('funds.pool_account_added', user=request.user, target=slot.label, detail=f'{slot.provider} {slot.external_id}')
        messages.success(request, f'{slot.label} is in the funding pools now.')
        if not renamed:
            messages.warning(request, f'The provider did not take the new name. Rename the account to "{slot.label}" there.')
        return redirect('funds:pool')
    found, error = [], ''
    try:
        found = pool_module.reusable()
    except pool_module.PoolError as exc:
        error = str(exc)
    return render(request, 'funds/pool_add.html', {
        'found': found, 'error': error, 'rest_days': pool_module.quarantine().days,
    })


# ---- the set-up wizard ----------------------------------------------------------------------

def _setup_events():
    """Events the host says funding can be set up for, each with a key that names it in the address."""
    path = getattr(settings, 'FUNDS_EVENTS', '')
    if not path:
        return []
    from django.utils.module_loading import import_string
    items = []
    for item in import_string(path)():
        owner = item['owner']
        meta = owner._meta
        items.append({
            'owner': owner, 'currency': (item.get('currency') or '').upper(), 'end': item.get('end'),
            'budget': item.get('budget'), 'app_label': meta.app_label, 'model': meta.model_name,
        })
    return items


@finance_required
def setup_pick(request):
    """Start of the wizard: choose the event."""
    events = _setup_events()
    for item in events:
        account = lifecycle.open_account_for(item['owner'])
        item['account'] = account
        item['balance'] = account.balance if account else None
    return render(request, 'funds/setup_pick.html', {'events': events})


@finance_required
def setup(request, app_label, model, pk):
    """One event's funding set-up: main account, the event's account, funding. Each step does its real action."""
    item = next((i for i in _setup_events()
                 if (i['app_label'], i['model'], i['owner'].pk) == (app_label, model, pk)), None)
    if item is None:
        raise Http404
    owner, currency = item['owner'], item['currency']
    provider = setup_module.funding_provider()
    here = redirect('funds:setup', app_label, model, pk)
    if request.method == 'POST' and provider is not None:
        action = request.POST.get('action')
        try:
            if action == 'main':
                wanted = request.POST.get('external_id', '')
                match = next((c for c in lifecycle.main_candidates(provider.provider_id) if c.external_id == wanted), None)
                if match is not None and match.currency != currency:
                    raise lifecycle.LifecycleError(f'This event is in {currency}, but that is a {match.currency} balance.')
                account = lifecycle.set_main_account(provider.provider_id, wanted)
                audit('funds.main_account_set', user=request.user, target=account.label, detail=f'{account.provider} {account.external_id}')
                messages.success(request, f'{account.label} is now the main account.')
            elif action == 'account':
                if not setup_module.progress(owner, currency, provider.provider_id)['main']:
                    raise lifecycle.LifecycleError(f'Set up the {currency} main account first.')
                account = lifecycle.open_account(owner, provider_id=provider.provider_id, currency=currency)
                audit('funds.account_opened', user=request.user, target=f'{app_label}.{model} {pk}', detail=account.label)
                messages.success(request, _opened_text(account))
            elif action == 'fund':
                account = lifecycle.open_account_for(owner)
                if account is None:
                    raise lifecycle.LifecycleError('Open the event account first.')
                try:
                    amount = _typed_amount(request)
                except InvalidOperation:
                    raise lifecycle.LifecycleError('Enter the amount as a number without commas, such as 1250.50.') from None
                warning = _over_budget_warning(request, account, amount)
                if warning:
                    raise lifecycle.LifecycleError(warning)
                lifecycle.fund_account(account, amount, moved_by_hand=bool(request.POST.get('moved_by_hand')),
                                       movement_id=request.POST.get('movement_id', ''))
                audit('funds.account_funded', user=request.user, target=account.label, detail=f'{amount} {account.currency}')
                messages.success(request, f'Moved {amount} {account.currency} into {account.label}.')
            else:
                raise lifecycle.LifecycleError('Unknown step.')
        except lifecycle.LifecycleError as exc:
            messages.error(request, str(exc))
        return here

    context = {'item': item, 'provider': provider, 'can_move': False}
    if provider is not None:
        state = setup_module.progress(owner, currency, provider.provider_id,
                                      skipped_funding=bool(request.GET.get('done')))
        context.update(state)
        context['can_move'] = provider.can('move')
        if state['current'] == 'main':
            try:
                context['candidates'] = [
                    c for c in lifecycle.main_candidates(provider.provider_id) if c.currency == currency]
            except lifecycle.LifecycleError as exc:
                context['candidates_error'] = str(exc)
        if state['account']:
            context['balance'] = state['account'].balance
            context['donor_reference'] = _donor_reference(state['account'])
            context['donation_accounts'] = _donation_accounts(state['account'])
        else:
            context['name_preview'] = lifecycle.jar_name(owner, currency)
    return render(request, 'funds/setup.html', context)


@finance_required
@require_POST
def reconcile_now(request):
    run = reconcile.run_check()
    audit('funds.reconciliation_run', user=request.user, target=f'run {run.pk}', detail=f'{run.difference_count} difference(s)')
    if run.difference_count:
        messages.warning(request, f'{run.difference_count} difference(s) found. Review and correct them below.')
    else:
        messages.success(request, 'Checked: the ledger matches the provider.')
    return redirect(f"{reverse('funds:reconciliation')}?run={run.pk}")


@finance_required
@require_POST
def reconcile_correct(request, pk):
    line = get_object_or_404(ReconciliationLine.objects.select_related('account'), pk=pk)
    try:
        entry = reconcile.correct(line, reason=request.POST.get('reason', ''))
    except reconcile.ReconcileError as exc:
        messages.error(request, str(exc))
    else:
        audit('funds.ledger_corrected', user=request.user, target=line.account.label, detail=entry.description[:200])
        messages.success(request, f'Ledger corrected for {line.account.label}.')
    return redirect(f"{reverse('funds:reconciliation')}?run={line.run_id}")


@finance_required
@require_POST
def return_excess(request, pk):
    account = get_object_or_404(FundAccount, pk=pk, kind=AccountKind.EVENT)
    try:
        amount = lifecycle.return_excess(account, moved_by_hand=bool(request.POST.get('moved_by_hand')),
                                         movement_id=request.POST.get('movement_id', ''))
    except lifecycle.LifecycleError as exc:
        messages.error(request, str(exc))
    else:
        audit('funds.excess_returned', user=request.user, target=account.label, detail=f'{amount} {account.currency}')
        messages.success(request, f'Returned {amount:.2f} {account.currency} to the main account.')
    return redirect('funds:account', pk=pk)
