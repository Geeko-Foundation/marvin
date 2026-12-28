# Todo index

One line per task, grouped by document. Done tasks are struck through, never removed.
Statuses: `open`, `in progress`, `blocked`, `done`.

Maintained by the `todo-docs` skill (`.claude/skills/todo-docs/SKILL.md`).

<!-- todo-index:start -->
| Doc | Task | Status | Suggestion |
|---|---|---|---|
| [accommodation-chat](accommodation-chat.md) | Server: enable the housekeeping timer | open | Run `systemctl list-timers marvin-housekeeping.timer`; `deploy.sh` already installs the units |
| [accommodation-chat](accommodation-chat.md) | Server: set `REDIS_URL` and `REDIS_REQUIRED=true` | open | Follow "Redis" in `chat/SETUP.md`; bind to 127.0.0.1 with a password |
| [accommodation-chat](accommodation-chat.md) | Server: confirm hold warnings appear live in an open room | open | Run `lodging_housekeeping` against a hold under 24h with a room open |
| [accommodation-chat](accommodation-chat.md) | Server: confirm which uvicorn the service runs | open | Keep `.venv/bin/uvicorn`; if `/usr/local/bin/uvicorn`, check its Python has all dependencies |
| [accommodation-chat](accommodation-chat.md) | Unread badge on the Stay & chat nav entry | open | Track a last-read time per member and count newer messages in `chat/context_processors.py` |
| [accommodation-chat](accommodation-chat.md) | Show hold times in the event's time zone, not UTC | open | Add a time zone to Event and convert in `OfferForm` and the templates |
| [accommodation-chat](accommodation-chat.md) | Policy nightly cap next to the suggested range | open | Add an optional cap per event, then flag hotels above it in the sidebar |
| [accommodation-chat](accommodation-chat.md) | Inbound email parsing for hotel replies | open | Defer; for now organisers use "Enter their reply" |
| [accommodation-chat](accommodation-chat.md) | Re-tick hotels in rooms opened before the policy tick | open | One-off data fix: tick known-good hotels in a data migration or by hand |
| [accommodation-chat](accommodation-chat.md) | Review untracked files before committing (`otp-codes.txt` first) | open | Delete or ignore `sandbox.txt`, `otp-codes.txt`, `.idea/`, `.junie/`; check for secrets |
| [accommodation-chat](accommodation-chat.md) | Let organisers paste a hotel picture by hand | open | Only if bot-protected sites are common; add an upload field on the hotel row |
| [toasts-app-wide](toasts-app-wide.md) | Toasts on the sign-up wizard and login page | open | Include `partials/toasts.html` and drop their own message loops in one change |
| [toasts-app-wide](toasts-app-wide.md) | Toasts on error pages | open | Do together with the wizard and login so messages are not duplicated |
| [toasts-app-wide](toasts-app-wide.md) | Toasts on the hotel pages | open | Include `partials/toasts.html` and `toast.js` in `hotel_base.html` |
| [toasts-app-wide](toasts-app-wide.md) | Push-alert toggle toast | open | Call `marvinToast` from `static/js/alerts.js`; start here, it is small |
| [toasts-app-wide](toasts-app-wide.md) | Dashboard live refresh failure toast | open | Handle `htmx:responseError` and `htmx:sendError`; clear on next success |
| [toasts-app-wide](toasts-app-wide.md) | Payments status toast | open | Raise a toast when a watched payment moves to sent or failed |
| [toasts-app-wide](toasts-app-wide.md) | "Already sending" toast in submit-once | open | Call `marvinToast('info', ...)` from `static/js/submit-once.js` |
| [toasts-app-wide](toasts-app-wide.md) | Wise bank setup progress toasts | open | Step-by-step info toasts from the progress view |
| [toasts-app-wide](toasts-app-wide.md) | Tests and CSS rebuild for the toast changes | open | Test each view renders the stack once; rebuild CSS per `css_build/README.md` |
| ~~[legal-documents](legal-documents.md)~~ | ~~T1: Delete chat messages after the event once payments are complete~~ | done | ~~Added `delete_finished_rooms` to run_housekeeping in chat/services.py; tested~~ |
| ~~[legal-documents](legal-documents.md)~~ | ~~T2: Serve the documents at /terms/ and /privacy/~~ | done | ~~Public `legal_page` view, two routes, `markdown` dependency, links in the page footer~~ |
| [legal-documents](legal-documents.md) | T3: Fill in the placeholders | open | Grep for bracketed placeholders; lawyer reviews cap and lawful bases |
| ~~[legal-documents](legal-documents.md)~~ | ~~T4: Decide retention for room records and hotel inquiries~~ | done | ~~Rooms go with their messages, the number of picks per hotel stays, hotel inquiries stay with the event~~ |
| ~~[legal-documents](legal-documents.md)~~ | ~~T5: Record which version of the terms a user accepted~~ | done | ~~Fields on UserProfile, sign-up checkbox, gate that re-asks when TERMS_VERSION changes~~ |
| [pluggable-bank-providers](pluggable-bank-providers.md) | T1: Decide whether to start (needs a real second adopter) | open | None yet, needs a decision on who the second adopter is and which bank |
| [pluggable-bank-providers](pluggable-bank-providers.md) | T2: Decide where bank details live | open | None yet, prefer the plug-in holding them over Marvin storing them |
| ~~[pluggable-bank-providers](pluggable-bank-providers.md)~~ | ~~T3: Write down the rule for contributors, now~~ | done | ~~Added to CONTRIBUTING.md and a new CLAUDE.md~~ |
| [pluggable-bank-providers](pluggable-bank-providers.md) | T4: Define a RecipientProvider interface | open | Design it against Wise plus the second adopter's bank |
| [pluggable-bank-providers](pluggable-bank-providers.md) | T5: Generalise the profile fields | open | RenameField migration; rehearse on a copy of production data |
| [pluggable-bank-providers](pluggable-bank-providers.md) | T6: Move Wise onboarding behind the provider | open | Move code in small steps with the Wise tests passing |
| [pluggable-bank-providers](pluggable-bank-providers.md) | T7: Webhook registry | open | A webhook_urls() hook on the gateway with its own signature check |
| [pluggable-bank-providers](pluggable-bank-providers.md) | T8: Build one reference plug-in | open | The second adopter's bank, or a SEPA pain.001 export |
| [pluggable-bank-providers](pluggable-bank-providers.md) | T9: Write the bring-your-own-bank guide | open | Put it in docs/ and link it from the README |
| ~~[event-funds-and-inbound-payments](event-funds-and-inbound-payments.md)~~ | ~~T1: Confirm the open points (45 days, conversion, default mode, alert recipients)~~ | done | ~~45 days for both; convert at sweep; pool accounts are virtual pass-through, shared intake as fallback; alerts to finance and committee~~ |
| ~~[event-funds-and-inbound-payments](event-funds-and-inbound-payments.md)~~ | ~~T2: Create the funds app~~ | done | ~~Mirror payments; test that funds never imports tsp or Wise code~~ |
| ~~[event-funds-and-inbound-payments](event-funds-and-inbound-payments.md)~~ | ~~T3: Models: accounts, append-only ledger, assignments~~ | done | ~~Forbid updates and deletes; corrections are new rows; payer data kept apart for clearing~~ |
| ~~[event-funds-and-inbound-payments](event-funds-and-inbound-payments.md)~~ | ~~T4: Provider interface (FundsProvider) and manual provider~~ | done | ~~Design it with Wise and the manual provider together; first piece of pluggable-bank-providers~~ |
| [event-funds-and-inbound-payments](event-funds-and-inbound-payments.md) | T5: Wise provider (accounts, investmentState, IBANs, movements, webhooks) | blocked | Built and checked against the docs, tested with a faked client; accounts, moves and idempotency confirmed in the sandbox; receiving details, statements and the incoming-transfer fetch are not (see T16) |
| ~~[event-funds-and-inbound-payments](event-funds-and-inbound-payments.md)~~ | ~~T6: Event account lifecycle (create, fund, sweep back at close)~~ | done | ~~`funds_event` command and finance buttons; close refused with open payments, held money or an overdraft~~ |
| [event-funds-and-inbound-payments](event-funds-and-inbound-payments.md) | T7: Inbound pool (assign, create only when needed, 10 slots per currency, USD/GBP/EUR only, 45-day quarantine) | blocked | Built and tested with a fake provider, off by default; needs Wise to issue account details for an account, which only a live check can show; run `funds_pool process` on the housekeeping timer |
| ~~[event-funds-and-inbound-payments](event-funds-and-inbound-payments.md)~~ | ~~T8: Matching (IBAN and window, reference with check digit, else suspense)~~ | done | ~~`funds/matching.py`; EVT0042-2 style references with a check digit; anything doubtful is held~~ |
| [event-funds-and-inbound-payments](event-funds-and-inbound-payments.md) | T9: Sweep to the event account, idempotent, with conversion record | blocked | Built and tested with a fake provider, off by default; live behaviour (conversion quote with a personal token) unproven, needs a supervised first run |
| [event-funds-and-inbound-payments](event-funds-and-inbound-payments.md) | T10: Suspense list, assignment and alerts | open | Reuse email and push alerts; show age |
| ~~[event-funds-and-inbound-payments](event-funds-and-inbound-payments.md)~~ | ~~T11: Weekly reconciliation and investmentState check~~ | done | ~~`funds_reconcile` plus a check on each balance notification; disagreements and corrections are ledger lines; never corrected silently~~ |
| [event-funds-and-inbound-payments](event-funds-and-inbound-payments.md) | T12: Returns and reversals | open | Mirror on_payment_returned; link with reversal_of |
| [event-funds-and-inbound-payments](event-funds-and-inbound-payments.md) | T13: Warn the approver when the account does not cover approvals | open | Read-only funds call from the review view; tsp never mentions Wise |
| [event-funds-and-inbound-payments](event-funds-and-inbound-payments.md) | T14: Pay outbound from the event account | open | Optional source account on the gateway call; do T16 first |
| [event-funds-and-inbound-payments](event-funds-and-inbound-payments.md) | T15: Clear payer details at archive | open | Add to archive_event; update the privacy document |
| [event-funds-and-inbound-payments](event-funds-and-inbound-payments.md) | T18: Funding screens and the "Funding" left-nav entry | in progress | Read-only screens, menu entry and event-card funds link built; still to do: actions as T6, T7, T10, T11 land |
| [event-funds-and-inbound-payments](event-funds-and-inbound-payments.md) | T16: Sandbox tests for the unconfirmed items | in progress | Accounts, moves and idempotency confirmed; per-account IBAN, statements and references not working or untested; needs a verified sandbox profile and a webhook URL |
| [event-funds-and-inbound-payments](event-funds-and-inbound-payments.md) | T17: Docs and CLAUDE.md rules for funds | open | Update CONTRIBUTING.md when the first provider exists |
| ~~[receipts-and-actuals-form](receipts-and-actuals-form.md)~~ | ~~T1: Decide how the actual cost relates to the receipt totals~~ | done | ~~Expense actual stays what finance pays on; receipt totals are evidence; warn on mismatch, never add currencies~~ |
| ~~[receipts-and-actuals-form](receipts-and-actuals-form.md)~~ | ~~T2: One form: expense lines with their receipts~~ | done | ~~Formset per receipt with an expense dropdown; keep upload checks; save in one transaction~~ |
| ~~[receipts-and-actuals-form](receipts-and-actuals-form.md)~~ | ~~T3: Write label_values from the fields, with one set of rules~~ | done | ~~Validate with parse_pairs/parse_total in receipts.py so form and CSV cannot disagree; reject, never repair~~ |
| ~~[receipts-and-actuals-form](receipts-and-actuals-form.md)~~ | ~~T4: Set Document.expense from the form~~ | done | ~~Dropdown of this request's approved lines, validated server side; optional~~ |
| ~~[receipts-and-actuals-form](receipts-and-actuals-form.md)~~ | ~~T5: Edit and delete existing receipts~~ | done | ~~Same form shows existing receipts; no backfill, they stay flagged until filled in~~ |
| ~~[receipts-and-actuals-form](receipts-and-actuals-form.md)~~ | ~~T6: Void the signature on every change that alters the PDF~~ | done | ~~Call agreement.void when the form has_changed(); add void tests~~ |
| ~~[receipts-and-actuals-form](receipts-and-actuals-form.md)~~ | ~~T7: Decide whether flagged receipts block signing~~ | done | ~~Needs a decision; recommended: block on missing or invalid values, warn on the rest~~ |
| ~~[receipts-and-actuals-form](receipts-and-actuals-form.md)~~ | ~~T8: Show the receipt problems before the signing step~~ | done | ~~Show Report.lines() under the form and beside the sign button~~ |
| ~~[receipts-and-actuals-form](receipts-and-actuals-form.md)~~ | ~~T9: Retention and privacy for the new data~~ | done | ~~Clear label_values and receipt_data documents at archive; update privacy.md~~ |
| ~~[receipts-and-actuals-form](receipts-and-actuals-form.md)~~ | ~~T10: Remove the old paths, update wording, tests and docs~~ | done | ~~Redirect the old URLs; update help, PRD and tests; add form tests~~ |
<!-- todo-index:end -->
