# TODO: Event funds, inbound donations and payment tracking

Status: in progress; T1 decided 2026-12-17
Updated 2026-12-15 (T2, T3, T4, T6 done; T5 built but unconfirmed; T18 in progress)

## Context

Each event should have its own money, so what has come in and gone out for it can be tracked and
reconciled. Some events take donations from outside donors (inbound); the rest are only funded by us
and pay requesters out (outbound). Tracking correct payments is the main requirement.

Today there is one Wise balance. `payments/gateways/wise_api.py` reads it (`list_balances`) and
`tsp/views.py` compares it to what events need (`_event_money`, `_shortfalls`). Nothing records money
per event, and nothing records incoming payments.

**Decisions made (2026-12-14)**

- A Wise **jar** (an event account here) is a `SAVINGS` balance. One account per event, one currency. Accounts can be created many
  times; a `STANDARD` balance is one per currency per profile, so event accounts are *not* standard ones.
- **IBAN-enabled "pool" accounts** with generic names are reused between events. There are 10 IBAN slots
  per currency. Create a pool account only when events overlap and need one.
- **Inbound is supported in USD, GBP and EUR only** (noted 2026-12-14). So at most 3 pools of 10 slots.
  Only EUR has a true IBAN. Wise issues local account details for the other two (account number and
  sort code or routing number), so read "IBAN" in this document as "account details". An event whose
  account is in another currency (for example CHF) can still take donations, but they arrive in one of the
  three and are converted at sweep.
- **Attribution:** an IBAN belongs to the event assigned to it at the payment's `occurred_at`, and the
  payment's reference must agree. A missing or conflicting reference means the money is **held in
  suspense**, never guessed. Payments that arrive late (after the window) are held too.
- **Shared intake account** (one IBAN, several events, routed by reference) is allowed as a per-event mode,
  for donors who can be given a reference. See the matching rules in T8.
- **Time limits:** 45 days. Assumed to apply both to how long after an event donations are still
  accepted and to the quarantine before an IBAN is reused. Confirm in T1.
- At event close, leftover money is swept back to the main balance, as a recorded movement.
- **Reconciliation** weekly. **Alerts** (suspense items, differences, pool exhausted) go to finance and
  the committee. **No donation page** for now. The approver is **warned**, not blocked, when an event's
  account balance does not cover what is approved.
- **Store as little as possible:** payer details only for the life of the event, then cleared.
- The Wise token is a personal token, not subject to SCA, so statement reads are expected to work. An account
  can only be used through the API while `investmentState` is `NOT_INVESTED`.

**Where it lives: a new Django app, `funds`.** The `payments` app sends money to people through
gateways. This is a different job: holding money per event, a ledger, matching incoming payments and
reconciling. Keep it provider-neutral and host-independent, as `payments` is: it must not import
`tsp`. An event is attached through a generic link or a small adapter, as `PayableAdapter` does. The
Wise parts of the provider live with the other Wise modules (`payments/gateways/wise*.py`), per
`CLAUDE.md`. `tsp` asks `funds` for an event's balance and never asks Wise.

**Not yet confirmed (test in the sandbox, T16):** whether every payment route (SEPA, SWIFT, Faster
Payments) passes the payer's reference through; transfer funding from a specific account; fees and
onboarding steps when ordering an IBAN.

## Tasks

### Decisions

- [x] ~~**T1: Confirm the open points.**~~ What the 45 days covers; whether donors paying in another
  currency are converted when swept (rate and fee recorded) or refused; the default mode per event
  (own IBAN or shared intake); who in finance and the committee gets alerts.
  - *Suggestion:* none yet, needs a decision from finance on those four points. Since inbound is only
    USD, GBP and EUR, conversion at sweep will be common for events budgeted in anything else, so
    record the rate and fee on the ledger row. Lean towards:
    45 days for both windows, convert at sweep and record the rate, shared intake as the default.
  - *Decided 2026-12-17:* (1) 45 days covers both the donation window and the quarantine. (2) Other
    currencies are converted at sweep, with rate and fee recorded. (3) Pool accounts are *virtual*: if a
    account can be given bank details, the pool account only carries the money through, and a sweep moves it
    into the event's named account, which has no inbound details of its own. Whether an account can be given
    details is still unproven and can only be tested in production (T16), so shared intake (one
    account, matched by reference) is the fallback and the sweep is built to work either way.
    (4) Alerts go to finance and the committee (the Finance and TSP Committee groups).

### Foundation

- [x] ~~**T2: Create the `funds` app.**~~ Scaffold, add to `INSTALLED_APPS`, no import of `tsp`.
  - *Suggestion:* mirror `payments` (`apps.py`, `registry.py`, `base.py`). Add a test that fails if
    `funds` imports `tsp` or any Wise module.

- [x] ~~**T3: Models.**~~ `FundAccount` (provider, external id, currency, kind: event, pool, shared intake,
  suspense, main; status). `LedgerEntry`, append-only: direction, amount, currency, provider and
  external id (unique together, so repeats are harmless), `occurred_at`, source (webhook, statement,
  manual), how it was matched, the event it is allocated to, a paired-movement id, and `reversal_of`.
  `InboundAssignment` (pool account, event, from, until, quarantine until). Payer fields with an expiry.
  - *Suggestion:* forbid updates and deletes in `save()` and in the admin; corrections are new rows.
    Money as `Decimal` with currency on every row. Keep payer name and reference apart from the
    permanent columns so T15 can clear them.

- [x] ~~**T4: Provider interface.**~~ `FundsProvider`: create an account, read a balance, move money between
  accounts (idempotent), list transactions since a time, and turn a notification into a common incoming
  payment. Load from a `FUNDS_PROVIDERS` setting. Include a manual provider that reads an imported
  statement file.
  - *Suggestion:* design it with the Wise implementation and the manual one together, so the shape is
    not Wise's. This is the first real piece of `todo/pluggable-bank-providers.md`.
  - *Done 2026-12-15:* `funds/base.py` (`FundsProvider`, `IncomingPayment`, `ProviderAccount`, with
    a `capabilities` set so a provider says what it cannot do), `funds/registry.py`,
    `funds/providers/manual.py` (statement CSV: `transaction_id, date, account, amount, currency,
    reference, payer`), `funds/ingest.py` and `manage.py funds_sync --provider manual --file ...`.
    Until matching (T8) exists, every credit is recorded as HELD on the account it arrived in, so it
    appears in suspense and nothing is guessed. Re-reading is harmless (unique provider id) and
    starts a day before the last payment seen, since notifications arrive out of order. Setting:
    `FUNDS_PROVIDERS`.

- [ ] **T5: Wise provider** (built and checked against the docs; waits on T16 to run it). In `payments/gateways/` (Wise modules only): create `SAVINGS` accounts; read
  `investmentState` and refuse anything but `NOT_INVESTED`; order IBANs; move money between accounts with
  an idempotency id; fetch an incoming transfer (reference, payer, `balanceId`, `accountDetailsId`);
  read statements; handle the webhooks `account-details-payment#state-change`,
  `incoming-transfer#credited` and `balances#update`.
  - *Suggestion:* the credited webhook is thin, so always fetch the incoming transfer. Sort events by
    `occurred_at`, since they can arrive out of order. Needs the webhook registry from
    `pluggable-bank-providers.md` T7, or a small Wise-only route as a first step.
  - *Built 2026-12-15, checked against the docs, not run:* `payments/gateways/wise_funds.py`
    (`WiseFundsProvider`). Creates `SAVINGS` accounts (name required, `X-idempotence-uuid`), refuses any
    account that is not `NOT_INVESTED`, moves money between accounts (same currency; conversion needs a
    quote with `payOut: BALANCE`, user token only, so it waits for T9), and reads incoming money
    two ways. Main route: `incoming-transfer#credited` carries only an id, so the transfer is
    fetched (`GET /incoming-transfers/{id}`, which gives payer, reference and balance). Backstop:
    the balance statement, re-read on `balances#update` and `account-details-payment#state-change`.
    Both record under Wise's reconciliation reference, so one payment seen both ways is recorded
    once. A failed fetch returns 502 so Wise retries; a failed statement is only logged. The
    existing signed `payments:wise_webhook` route does this; move it to a registry route when
    `pluggable-bank-providers.md` T7 exists. Needs `USE_WISE`. Tests use a faked client.
    - *Update:* the run against the sandbox is recorded under T16; parts 1, 2 and 4 below were
    confirmed as risks (statements are SCA-rejected, and no per-account details could be ordered).
- *Found in the docs, to resolve in T16:* (1) `account-details-orders` takes only a currency, so
    it cannot give an account its own IBAN. `bank-details` (`targetAccountId`) can, but Wise support has
    to enable it, it needs a user token (not a personal one), and the docs do not say it accepts a
    SAVINGS account. If it does not, the "IBAN per account" design needs rethinking, for example one
    standard balance per currency with matching done by reference only. (2) Statements are SCA
    protected outside US, AU, NZ, SG, CA and MY, and the docs do not say a personal token is exempt,
    which weakens T11's weekly check if it fails. (3) The incoming transfer is documented only under
    `/2026Q4`, while our client uses legacy paths on `api.transferwise.com`; confirm that host
    serves it. (4) The `account-details-payment` webhook has no payer reference. (5) Only statement
    type `DEPOSIT` is accepted as a bank deposit; `INCOMING_CROSS_BALANCE` looks like our own account
    movements. Cost and per-currency limits for account details are not stated.

### Event money

- [x] ~~**T6: Event account lifecycle.**~~ Create an account named `EVT0042 <event>` when the event is funded;
  fund it from the main balance as a recorded pair of entries; at close, sweep what is left back.
  - *Suggestion:* a management command and a button for finance. Refuse to close while payments
    are still open.
  - *Done 2026-12-15:* `funds/lifecycle.py` (`open_account`, `fund_account`, `close_account`, `move`),
    `manage.py funds_event open|fund|close <app.model> <pk>`, and finance-only buttons on the event
    account page (create the account from the "no account yet" page, fund, close and sweep back). A movement
    is two ledger rows sharing a `movement_id`, which is also the provider's idempotency key, so a
    retry (`--movement-id`) never moves money twice. Close is refused while the host reports open
    payments (`FUNDS_CLOSE_CHECKS`; `tsp/funds_checks.py` counts approved or waiting requests and
    payments not yet finished), while money is held, or when overdrawn. Needs a `MAIN` account per
    provider and currency: finance sets it on the Funding page's "Main accounts" tab (or
    `funds_main <provider> --use <balance id>`), which reads the provider's own balances; finance is
    warned by a toast on the Funding pages until one exists. A provider that cannot move money (manual) needs
    "moved by hand". Same-currency only until T9. Accounts are named `DE-EUR:opensuse-conference`
    (country, currency, slug of the event name) by `tsp.funds_checks.account_name`, set in
    `FUNDS_ACCOUNT_NAME`; this needed a new optional `Event.country` (two letters, in the committee's
    event form), and an event without one gets `XX`. Not run against the Wise sandbox: funding an account
    from the main balance there is untested, and the account itself stays at Wise after close.

- [ ] **T7: Inbound pool** (built and tested with a fake provider; needs a live check, see T16). Assign a free pool account to an event that needs inbound money, create one
  only when events overlap, cap at the 10 slots per currency (a setting) and only for USD, GBP and EUR
  (also a setting, not hard-coded), queue and alert when none is free, and release one only after 45 days of quarantine and a zero balance.
  - *Suggestion:* `InboundAssignment` rows are the history; never overwrite one. A free-slot query
    must treat quarantine as taken.
  - *Built 2026-12-18:* `funds/pool.py` and `manage.py funds_pool assign <app.model> <pk> --currency
    EUR --until YYYY-MM-DD` / `funds_pool process`. A slot is free for a period only if no
    assignment's span (start to end of quarantine) overlaps it and it holds nothing; a slot is
    opened (with its payment details, new `FundAccount.receiving_details`) only when none is free
    and fewer than `FUNDS_POOL_SLOTS` exist; otherwise the request joins a queue (`PoolWaiting`),
    finance and the committee are alerted, and `funds_pool process` serves it oldest first as
    slots free up (run it on the housekeeping timer). The event's account page shows donors where to
    pay and the reference. Refused when inbound is off, for currencies outside
    `FUNDS_INBOUND_CURRENCIES`, or when the event has no open account. **Unproven:** it relies on
    Wise issuing account details for an account (`bank-details` with `targetAccountId`, which Wise
    support must enable and which needs a user token). You have been told an account can have details;
    the sandbox could not show it. A refusal is reported and leaves nothing behind. Not built: ending
    an assignment early.
  - *Form added 2026-12-18:* the Funding Pools tab is always shown; finance gets a "Create Inbound
    Funding Pool" button (`/funds/pool/new/`) with a form: event, currency, and the first and last
    day of donations (prefilled from the event). The list of events comes from the host through
    `FUNDS_INBOUND_EVENTS` (`tsp.funds_checks.inbound_events`: events not yet over), limited to
    those with an open account; a submitted event is checked against that list, never trusted.

- [x] ~~**T8: Matching.**~~ First the IBAN and the time window; then the reference must agree. For shared
  intake the reference is an event code such as `EVT0042-7`, with a check digit, matched ignoring
  case, spaces and dashes. Exactly one valid, open code is a match; anything else goes to suspense.
  - *Suggestion:* pure functions with a table of example references as tests. Record which rule
    matched each payment on the ledger row.
  - *Done 2026-12-17:* `funds/matching.py`. A reference is `EVT0042-2` (event number plus a Luhn check
    digit, so one wrong or swapped digit is rejected), found ignoring case, spaces, dashes and dots,
    inside other text. A pool account matches only inside an `InboundAssignment` window and with a
    reference naming that same event; shared intake needs exactly one valid code naming an event
    with an open account; anything else is held with a reason. The matched rule is on the ledger row
    (`matched_by`) and the event account in the new `LedgerEntry.allocated_to` (migrations 0003, renamed in 0004). The
    account page shows finance the reference to give donors. Limit: `funds` does not know when an
    event ended, so for shared intake the 45-day donation window is not enforced; closing the
    event's account (T6) is the cut-off. Only active when `FUNDS_INBOUND_ENABLED`.

- [ ] **T9: Sweep** (built and tested with a fake provider; live behaviour unproven, see T16). Move each credit from the pool or shared account to the event account as one movement,
  idempotent, keyed on the incoming transfer. Record a conversion (rate and fee) if the currencies
  differ. A failed or half-done sweep leaves the money visibly in the pool account and alerts.
  - *Suggestion:* run it in `transaction.on_commit` from the webhook, with a retry command for
    anything left over. Pool accounts must be at zero after a clean run.
  - *Built 2026-12-17:* `funds/sweep.py` and `manage.py funds_sweep [--dry-run]`. One movement per
    credit, keyed `sweep-<entry id>`, so a retry or repeat never moves it twice (swept is derived
    from that movement, since ledger rows are never edited). The webhook sweeps after recording; a
    sweep failure never fails the webhook, leaves the money visible in the pool account, and pushes
    an alert to Finance and the committee (push and log only; no email yet). Other currencies use
    the provider's new `convert` capability and record original amount, rate and fee on the event
    row. **Off by default** (`FUNDS_INBOUND_ENABLED`); `FUNDS_SWEEP_RUN_LIMIT` caps one run per
    currency for the first live runs. **Unproven at Wise:** the conversion needs a quote with
    `payOut: BALANCE`, which the docs list for a user token only (a personal token may be refused,
    which would show as a failed, alerted sweep); the docs do not say whether the movement also needs
    the balance ids; and statement re-reads are SCA-blocked. First live run: `funds_sweep --dry-run`,
    then one small transfer you send yourself with a low run limit.

- [ ] **T10: Suspense handling.** A list for finance and the committee of money held, with who it
  came from and when; assign it to an event as a recorded movement; alert on new items.
  - *Suggestion:* reuse the existing email and push alerts. Show age, so nothing sits unnoticed.

- [x] ~~**T11: Weekly reconciliation.**~~ For every account, compare the ledger sum to the balance Wise
  reports; pool accounts should be zero; all accounts plus the main balance should equal the account total.
  Report differences and alert; never correct them silently. Also warn if any account is not
  `NOT_INVESTED`.
  - *Suggestion:* a management command run by the existing housekeeping timer, with the result stored
    as a record finance can read.
  - *Done 2026-12-18:* `funds/reconcile.py`, `manage.py funds_reconcile [--if-due]` (added to
    `marvin-housekeeping.service`, which runs hourly, so `--if-due` makes it weekly), and a
    "Check now" button on the Reconciliation tab. It compares every account the provider can report
    on (not the main balance, only part of whose movement is ours) with the ledger, reading both under
    a lock on the account so a movement Marvin is making is not mistaken for a difference. A
    difference is never corrected silently: it writes a **disagreement** ledger line (no money, shown
    on the account's ledger), alerts finance and the committee, and stays open until finance
    **corrects** it with a reason, which adds a **correction** ledger line moving the ledger to the
    provider's figure; the two lines share a `recon-<id>` movement id. A ledger that catches up by
    itself is closed with a zero correction that says so. Closing an event's account is refused while
    a disagreement is open. Also reported: a pool account still holding money, and any account the
    provider says is not `NOT_INVESTED`. **Also on each Wise `balances#update` notification:** that
    balance is checked straight away (after `FUNDS_RECONCILE_SETTLE_SECONDS`, since the payment's own
    notification can arrive later) and only a difference leaves a record. **Unverified:** whether Wise
    sends `balances#update` for a move made between your own balances in its app; the weekly check is
    the safety net either way. Not built: the "all accounts plus main equal the account total" check.
    *No duplicate accounts:* `open_account` lists the provider's accounts first (Wise allows two of one name)
    and uses one of the same name and currency instead of creating another; a closed account of the same
    event is reopened; one recorded for something else is refused; two at the provider, or a listing
    that fails, stops it with nothing opened. Pool slots (`Pool EUR 01`) do the same, fetching the existing account's payment details
    first (`receiving_details_for`; refused if they cannot be fetched).
    *Budget:* `funds/budget.py` compares an event account with the budget the host names in
    `FUNDS_EVENT_BUDGET` (`tsp.funds_checks.event_budget`, i.e. `Event.budget`; same currency only).
    Money held is split into funded (net moved from the main account) and other (donations). Funding
    that would take the balance past the budget (donations count) warns and needs the "Fund even
    though it is over budget" tick, which is audited; the account page and overview show the budget;
    over budget through donations is shown as good news; "Return excess" sends only the excess
    funding back to the main account. Not blocked: it is a warning by decision.
    *Subscriptions:* `manage.py wise_subscribe` (dry run unless `--apply`) creates the four Wise
    webhook subscriptions. Run against the Wise sandbox on 2026-12-18: list and create work with the
    personal token (four subscriptions, address on Railway). Delete untested. Still to do: set
    `WISE_WEBHOOK_PUBLIC_KEY` (sandbox key) on that deployment, then confirm deliveries arrive.
    *Added 2026-12-18:* each `balances#update` is kept as a `BalanceEvent` (credit or debit, amount,
    balance after, Wise's label and reference, step and delivery ids) and set against Marvin's own
    ledger (same account, direction, amount and currency within 10 minutes). One nothing accounts for,
    after a short wait for the ledger to catch up, alerts finance and the committee immediately and is
    named on the disagreement line; corrections acknowledge it. The main balance is recorded but never
    raised (finance also uses Wise's app there). A list of what the provider reported is on the
    Reconciliation tab, so it can be seen whether app moves arrive at all. The docs say "credited or
    debited" with no exception for the app; still unconfirmed in practice.

- [ ] **T12: Returns and reversals.** A payment that comes back is a new ledger row against the same
  allocation, linked by `reversal_of`.
  - *Suggestion:* mirror `PayableAdapter.on_payment_returned`; test inbound and outbound returns.

### Connecting to the rest of Marvin

- [ ] **T13: Warn the approver.** When approving a request, show the event account's balance against what
  is already approved, as a warning that does not block.
  - *Suggestion:* a read-only `funds` call from the review view; `tsp` must not mention Wise.

- [ ] **T14: Pay from the event account.** Outbound payments for an event take their money from that
  event's account, and the payment record names the source.
  - *Suggestion:* extend the gateway call with an optional source account; Wise already funds a
    transfer from a balance. Do T16 first to confirm funding from a specific account.

- [ ] **T15: Data minimisation.** Clear payer name and reference when the event is archived, and keep
  the amount, date, transaction id, event and how it was matched. Do not store payer account numbers
  (at most the last four digits).
  - *Suggestion:* add it to `archive_event`, and update the privacy document
    (`todo/legal-documents.md`) to say what is kept and for how long.

### Interface

- *Wizard added 2026-12-18:* **Set up event funding** (`/funds/setup/`, finance only; button on the
  Funding overview and on an event with no account). One screen per event walks through the main
  account, the event's account and funding (optional, amount left empty), then a summary with the
  donor reference and a link to create an inbound funding pool (kept separate). Each step does its
  real action when pressed; progress is read from real data so it can be resumed; steps are enforced
  in order on the server. Closing stays on the account page. The event list and budget come from the
  host through `FUNDS_EVENTS` (`tsp.funds_checks.fundable_events`). **Open:** nothing stops funding an
  event above its budget (the budget is the host's; see a funding check like the close checks).

- [ ] **T18: Funding screens and the "Funding" menu entry** (in progress). Add a "Funding" entry to the left
  navigation (`templates/includes/leftnav.html`) that opens the funds overview. Build the screens
  from the mockup in `docs/mockups/funds.html`: overview (stat tiles, alerts, event account table), the
  event "Funds" tab with its ledger, suspense queue, inbound pool grid, and weekly reconciliation.
  The approver warning is T13, not this task.
  - *Suggestion:* put the views, urls (`app_name = "funds"`, overview at `funds:overview`) and
    templates in `funds/`, and add the entry after "Payments", shown only to finance and the
    committee (the people who get the alerts; check which profile flags that means, as
    `profile.is_finance` alone leaves the committee out). Mark it active with
    `request.resolver_match.app_name == 'funds'`, as "Payments" does. Use "account details" and
    "provider" in labels, never "IBAN" or "Wise". Start read-only over the ledger as soon as T3
    exists, fed by the manual provider (T4); add suspense, pool and reconciliation as T7 to T11
    land. The event "Funds" tab is the one piece that lives on a `tsp` page, so include it as a
    template fragment fetched from `funds`, not as `tsp` code that reads the ledger. Rebuild the
    CSS per `css_build/README.md`, since the mockup uses classes (`stats`, `collapse`, `modal`) the
    purged stylesheet may lack.
  - *Done 2026-12-14:* the "Funding" entry (finance and committee, via `profile.is_committee`) and
    four read-only screens over the ledger: overview, event account page with ledger, suspense,
    inbound pool, reconciliation (also `ReconciliationRun` and `ReconciliationLine` models). The
    stylesheet is rebuilt. The event card (`tsp/events/_card.html`) now shows the account balance and a
    "Funds for this event" link to committee and finance, through the `event_funds` tag from `funds`
    (there is no single event page, so the card is where it lives). **Still to do:** assigning suspense (T10), creating and funding accounts (T6), the pool actions
    (T7) and the weekly check that fills the reconciliation page (T11); the approved and shortfall
    columns, which need the host's data and belong with T13. Settings: `FUNDS_INBOUND_CURRENCIES`,
    `FUNDS_POOL_SLOTS`, `FUNDS_WINDOW_DAYS`, `FUNDS_SUSPENSE_WARN_DAYS`.

### Proving it

- [ ] **T16: Sandbox tests** (partly done 2026-12-15, see below). Check that references arrive
  across the payment routes, that a transfer can be funded from an account, what ordering an IBAN costs and
  requires, and that `investmentState` is read correctly. Use the sandbox's bank-transaction simulation.
  - *Suggestion:* do this first for the unconfirmed items; the answers change T5 and T14.
  - *Result, sandbox, 2026-12-15 (the configured token, sandbox host only):*
    - **Works:** creating a `SAVINGS` account; replaying the same idempotency key returns the same account;
      `investmentState` is `NOT_INVESTED` on new accounts; a simulated top-up of the standard EUR
      balance; moving money from the standard balance into an account (same currency, rate 1, no fee), and
      a repeated key moves money once. The test account was emptied and deleted afterwards.
    - **Does not work:** `bank-details` (the only call that targets one balance) gave 404 and 400, so
      an account cannot be given its own IBAN this way. `account-details-orders` serves only the standard
      balance per currency, stayed `PENDING_USER` (verification) after the simulated verification, and
      creating an order returned a 500. Statements returned 403, SCA rejected, on both path styles.
    - **Standard-balance details (second run, same day):** not obtainable either. For both the
      business and the personal sandbox profile, `GET /v1/profiles/{id}/account-details` lists
      EUR, GBP, USD and eight more currencies as `AVAILABLE`, with `id: null` and `balanceId: -1`, and
      the IBAN and account numbers are masked (`BE29 9670 xxxx xxxx`), so they are previews, not
      issued details. `GET /v1/borderless-accounts` shows `bankDetails: null` for every balance. An
      `account-details-orders` order is accepted for the personal profile but sits at
      `VERIFICATION: PENDING_USER`, and for the business profile it returns a 500. The simulated
      verification calls answer 200 but change nothing, probably because Wise documents them as
      user-token only and this is a personal token. The `/v3` and `/v1` `account-details` POST calls
      are 404. Getting past this needs a user (OAuth) token, or verifying the sandbox profile in
      Wise's sandbox web UI.
    - **Renaming an account (2026-12-17, sandbox):** the docs list no rename call, but
      `PATCH /v4/profiles/{id}/balances/{balanceId}` with `{"name": ...}` changed an account's name in the
      sandbox (empty reply; `PUT` and `POST` on the same path, and `/v1`, `/v2` paths, were 404).
      Undocumented, so not relied on and not yet checked on the live host. The account's name is still
      treated as "named at creation": the funds screens show the event's current name beside it.
      Repeated on 2026-12-28: only `/v4` accepts it (`/2026Q4` answers 404) and nothing but the name changes.
      Used since then when an account joins the pool; if Wise refuses, finance is asked to rename it there.
    - **Reading issued details (2026-12-28, sandbox):** `GET /v1/profiles/{id}/account-details` now lists issued
      details for EUR, GBP and USD, each with the `balanceId` it pays into (`/2026Q4` answers 404). All three
      belong to main balances. **Not yet seen:** an account other than a main balance with details of its own.
    - **Not tested:** that the payer's reference arrives (no receiving details, so the simulated bank
      payment answered 400 "No account details found"); what an order costs; funding a transfer to a
      person from an account; the incoming-transfer reply; webhooks; moving between currencies.
    - **Needs from you or Wise:** a sandbox profile that can be issued receiving details (try the
      `PENDING_USER` verification in the sandbox UI, or ask Wise support to enable `bank-details`),
      and a public HTTPS URL for webhooks. Until then T7 (a pool of IBANs, one per account) cannot be
      built or checked.
    - **Design consequence for T1/T7:** if per-account details are not possible, receiving details belong
      to the standard balance, one set per currency, so every donation lands in the main balance and
      is attributed by reference only (the "shared intake" mode), then moved to the event account. The
      pool of 10 slots per currency would not exist. Decide this before building T7 to T9.

- [ ] **T17: Docs and rules.** Describe the app and its rules in the README, and add it to `CLAUDE.md`
  (`funds` must not import `tsp` or Wise code).
  - *Suggestion:* update `CONTRIBUTING.md` when the first provider exists.

## Suggested order

T16 (answers the unknowns) and T1 first. Then T2, T3, T4. Then T5 and T6 for events funded by us,
which is the simpler half and already useful. Then T7 to T12 for inbound. T18 can start once T3 and T4 exist (read-only overview first) and grow
with each task after. T13, T14 and T15 last.

## Checks when building

- A repeated webhook or retried sweep never creates a second ledger row or a second movement.
- Pool accounts are zero after a clean run, and the weekly check passes with the sandbox.
- A payment with no reference, a bad code, a closed event, or arriving late lands in suspense.
- Asking for inbound in a currency other than USD, GBP or EUR is refused with a clear message.
- A reused IBAN cannot misattribute a late payment from the previous event.
- No Wise code is imported by `funds` or `tsp`, and the existing Wise tests pass unchanged.
