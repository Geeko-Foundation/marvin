# TODO: Pluggable bank providers (bring your own bank)

Status: parked until a second organisation needs it
Updated 2026-12-11

## Context

Marvin pays requesters through Wise. The sending side is already pluggable: `payments/base.py`
defines `PaymentGateway` and `PayableAdapter`, `payments/registry.py` loads them from
`settings.PAYMENTS_GATEWAYS`, and Wise (`payments/gateways/wise.py`) plus a manual gateway
(`payments/gateways/manual.py`) are two plug-ins. `USE_WISE=False` already runs Marvin without
Wise, with finance recording payments made elsewhere.

What is not pluggable is **recipient setup**: Wise is wired into the profile, onboarding, views
and webhooks. Someone with a different bank could write a gateway today, but could not collect or
verify their requesters' bank details without changing core code.

Where Wise is hard-wired:

- `profile/models.py`: `wise_account_id`, `wise_recipient_verified_at`, `is_wise_recipient_ready`,
  `requires_wise_banking`
- `tsp/models.py`: `TravelRequest.payout_currency()` depends on `wise_account_id`
- `profile/services/wise_recipient.py`, `wise_banking_options.py`, `wise_verification.py`, and
  `BankingMethod` (its values mirror Wise account types); currency lists such as
  `SUPPORTED_CURRENCIES` in `payments/gateways/wise_api.py`
- `tsp/views.py` (about 60 mentions), the webhook route in `payments/webhooks.py`, the balance fetch

Decision recorded: **not worth doing without a concrete second adopter.** A refactor touches the
code that moves money, and Geeko gains nothing from it. Until then, keep new Wise-only logic out of
shared code (T3). Wise features such as recipient verification, per-currency account rules, balance
checks, CSV batch upload and sandbox simulation stay Wise capabilities. They must never become
requirements of a shared interface, and no Wise behaviour may be lost.

## Tasks

- [ ] **T1: Decide whether to start.** Start only when a real organisation commits to running Marvin
  with another bank.
  - *Suggestion:* none yet, needs a decision on who the second adopter is and which bank or API
    they use. Their bank shapes the interface, so scope T4 to it and not to every possible bank.

- [ ] **T2: Decide where bank details live.** Wise holds the account details and Marvin stores one
  numeric id. A generic bank usually needs the account numbers somewhere.
  - *Suggestion:* none yet, needs a decision between (a) the plug-in holds the details with the
    bank, as Wise does, and Marvin stores only a reference, or (b) Marvin stores them encrypted,
    which adds retention, access and GDPR duties. Prefer (a); the choice sets the shape of T4.

- [x] ~~**T3: Write down the rule for contributors, now.**~~ New payment features go through
  `PaymentGateway` and `PayableAdapter`, and Wise-only logic stays in the Wise modules and does not
  spread into `tsp/views.py` or `tsp/models.py`. Done 2026-12-11: added to `CONTRIBUTING.md` and a
  new `CLAUDE.md`.
  - *Suggestion:* a skill was not the right place: it fires on particular tasks, and this rule
    applies to all payment work. If it keeps being broken, add a check that fails when shared code
    imports the Wise modules, with a baseline for what is already there.

- [ ] **T4: Define a `RecipientProvider` interface.** Next to `PaymentGateway` in
  `payments/base.py`: `required_fields(country, currency)`, `create_or_update(profile, details)`,
  `is_ready(profile)` and a status call.
  - *Suggestion:* design it against the Wise implementation plus the second adopter's bank. Keep
    Wise extras as optional capabilities of the Wise provider.

- [ ] **T5: Generalise the profile fields.** Rename `wise_account_id` and
  `wise_recipient_verified_at` to provider-neutral names, for example `payout_account_ref` and
  `payout_verified_at`, with a migration. Make `is_wise_recipient_ready`, `requires_wise_banking`
  and `payout_currency()` provider-neutral.
  - *Suggestion:* use `RenameField` so no data moves. Rehearse against a copy of the production
    database first. Keep the old names as properties for one release if other code reads them.

- [ ] **T6: Move Wise onboarding behind the provider.** Drive the banking form and verification
  from the provider instead of `profile/services/wise_*.py`, and make `BankingMethod` and the
  currency lists come from the active provider.
  - *Suggestion:* move code, don't rewrite it. Do this in small steps, each keeping the existing
    Wise tests passing.

- [ ] **T7: Webhook registry.** Let each gateway register its own endpoint and signature check
  instead of the Wise-specific route in `payments/webhooks.py`.
  - *Suggestion:* a `webhook_urls()` hook on the gateway, included by `payments/urls.py`, with
    signature verification supplied by the gateway.

- [ ] **T8: Build one reference plug-in.** A second real gateway and recipient provider, to prove
  the interface. The first extra implementation will show what T4 missed.
  - *Suggestion:* the second adopter's bank, or a SEPA pain.001 file export if they have none.

- [ ] **T9: Write the "bring your own bank" guide.** What to implement, how to list it in
  `PAYMENTS_GATEWAYS`, what the status and webhook contracts are.
  - *Suggestion:* put it in `docs/` and link it from the README.

## Suggested order

T3 now (small, no risk), T1 and T2 when a second adopter appears, then T4, T5, T6, T7, T8, T9.

## Checks when building

- Every existing Wise test (`payments/test_wise_payments.py`, `test_wise_batches.py`,
  `test_webhook.py`, `tsp/test_wise_*.py`) passes unchanged after each step.
- A requester can still finish sign-up, a payment can still be sent, and a webhook still moves a
  payment to its final state, tried against the Wise sandbox.
- Wise features (verification, balance, CSV batch, advances and returns) all still work.
- The field-rename migration runs forwards and backwards on a copy of real data.
