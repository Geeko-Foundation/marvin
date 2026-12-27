# TODO: One form for receipts and actual costs

Status: open, nothing built yet. The agreement PDF cannot be used for real until this is done. Updated 2026-12-24.

## Context

The signed agreement now includes the receipts (`tsp/services/receipts.py`, called from `tsp/services/agreement.py`):
each scan with its ID and cost beneath it, a `receipts.csv` attached to the PDF and filed as a separate copy, and a
summary table with totals per currency at the end. That work reads data that **no screen can enter yet**:

- `Document.label_values`: ASCII `Label: value` lines per receipt (`Total`, `Currency`, `Merchant`, `Date`,
  `Category`, plus any extra labels). Nothing writes it, so every receipt is flagged "currency is missing, total is
  missing" and the summary lists everything as flagged.
- `Document.expense`: the expense line a receipt backs. Nothing sets it, so every caption says "cost not linked".

Today the requester does this in two places:

- Actual costs: `request_actuals` (`/requests/<pk>/actuals/`, `ExpenseActualFormSet` in `tsp/forms.py`), one
  `actual_amount` and `actual_currency` per approved line.
- Receipts: the "Documents" card on the request page (`request_document_upload`, `DocumentUploadForm`), a kind and a
  file per row, with `request_document_delete` to remove one.

Both change what the agreement says, so both already void a signature (`agreement.void`, `agreement.is_current`).
The two need to become one step so that each receipt is tied to a cost line and carries its values. Related:
[legal-documents](legal-documents.md) T4 (retention).

## Tasks

- [ ] **T1: Decide how the actual cost relates to the receipts.** The expense line keeps its own `actual_amount` and
  `actual_currency` (used for payout by `Expense.payout_value`), and the receipts now carry totals too. They can
  disagree.
  - *Suggestion:* needs a decision on which is the truth. Recommended: the expense's actual cost stays what the
    requester types and finance pays on; the receipt totals are evidence. Show a warning (not a block) on the form
    when the receipts linked to a line, in that line's currency, add up to something other than its actual cost.
    Never add receipts in different currencies together.

- [ ] **T2: One form: expense lines with their receipts.** Replace the separate actuals page and upload card with one
  page. Under each approved expense line: its actual amount and currency, then its receipts, each with file, kind
  (receipt or invoice), merchant, date, category, currency and total, and "add another receipt".
  - *Suggestion:* a formset of expense forms with a nested formset of receipt forms, or one flat receipt formset with
    an expense dropdown (simpler, and lets a receipt be added without first picking a line). Keep the existing
    multi-file row pattern from `request_document_upload`, the 10 MB limit, extension and signature checks in
    `DocumentUploadForm`, and the rule that only the requester can change these while the state is ACCEPTED. Save in
    one transaction so a bad row saves nothing, as the upload view does now.

- [ ] **T3: Write `label_values` from the fields, with one set of rules.** The form's fields become the `Label: value`
  lines, with the labels the summary expects: `Merchant`, `Date`, `Category`, `Currency`, `Total`. Extra labels
  stay possible for other values.
  - *Suggestion:* put the validation next to the parsing in `tsp/services/receipts.py` (`parse_pairs`,
    `parse_total`, the currency pattern) and call it from the form's `clean`, so the form and the CSV can never
    disagree about what is valid. Reject, do not repair: a missing or invalid currency or total is an error on the
    form, not a guess. Keep labels ASCII.

- [ ] **T4: Set `Document.expense` from the form, and say what an unlinked receipt means.** A receipt may back one line,
  or none (a general receipt).
  - *Suggestion:* the dropdown lists only this request's approved lines, validated server side. Leave it optional and
    keep "cost not linked" in the caption for receipts with no line. Check the foreign key on submit so a tampered
    value from another request is refused.

- [ ] **T5: Edit and delete existing receipts.** Requesters need to correct a value or a link after upload, and
  receipts already uploaded have no values.
  - *Suggestion:* the same form shows existing receipts with their values and link and lets the requester change them
    or delete them (`request_document_delete` stays, or moves into the form). Do not backfill values from file
    contents or guess currencies: existing receipts stay flagged until a person fills them in. Say so on the
    request page.

- [ ] **T6: Void the signature on every change that alters the PDF.** Changing a total, currency, link or file, adding
  or removing a receipt, all change the agreement. Adding and removing files already voids it; the new form has to
  do the same for the values and links.
  - *Suggestion:* call `agreement.void(travel_request, request.user)` when the form `has_changed()`, with the same
    message as `request_actuals` ("You changed the costs, so the agreement needs signing again"). Add to the existing
    void tests: a changed `label_values` voids, and an unchanged save keeps the signature.

- [ ] **T7: Decide whether flagged receipts block signing.** Today a requester can sign with receipts that are
  flagged, skipped or not linked. The PDF and the signing page say so, but nothing stops it.
  - *Suggestion:* needs a decision. Options: allow it (current behaviour, the flags are on the record); block
    signing while any receipt has a flag; or block only on missing or invalid total or currency. Recommended: block
    on invalid or missing values, which the form now lets people fix, and only warn on skipped scans and shrunk
    receipts.

- [ ] **T8: Show the receipt problems before the signing step.** The notes are only visible on the signing page.
  - *Suggestion:* show the same `Report.lines()` under the combined form and on the request page next to the
    "Review and sign agreement" button, so problems are fixed before reaching the signing page. Reuse
    `agreement.render_with_report`; consider caching, as each render redraws every page.

- [ ] **T9: Retention and privacy for the new data.** Merchant, date and amounts per receipt are personal data, and
  `receipts.csv` is a second copy of them.
  - *Suggestion:* clear `label_values` and delete the `receipt_data` documents when an event is archived, together
    with the receipts themselves (see [legal-documents](legal-documents.md) T4), and mention receipt values and the
    CSV in `templates/legal/privacy.md`. Both stay behind `document_download`; never add a route that serves them.

- [ ] **T10: Remove the old paths, update wording, tests and docs.**
  - *Suggestion:* take the actuals page and the upload card out once the new form covers them (links in
    `detail.html`, `accept.html`, `tsp/help/actuals.html`, `_progress.html`), keep the URLs working with a
    redirect, update `todo/index.md`, the PRD, and the tests in `tsp/test_meeting_fixes.py` and
    `tsp/test_agreement.py` that post to the old views. Add form tests: bad currency, bad total, non-ASCII label,
    receipt linked to another request's line, another user's request, wrong state.

## Suggested order

T1 (decision), T3 and T4 (data rules), T2 (the form), T6 (voiding), T5 (edit and delete), T8, T7 (decision, then
build), T9, T10.

## Checks when building

- `manage.py check`, `makemigrations tsp profile payments --check --dry-run` and `manage.py test` (CI runs
  PostgreSQL as well as SQLite).
- Render an agreement from receipts entered through the form and confirm the CSV, summary and captions agree.
- Receipts stay private: nothing here may serve a file except `document_download`.
