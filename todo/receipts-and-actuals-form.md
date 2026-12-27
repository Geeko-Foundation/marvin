# TODO: One form for receipts and actual costs

Status: done. T1 and T7 are decided as recommended below. Updated 2026-12-27.

## Context (before the form was built)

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

- [x] ~~**T1: Decide how the actual cost relates to the receipts.**~~ Done, as recommended: finance pays on the actual
  cost, and `receipts.differences` words a warning when a line's receipts add up to something else. Receipts alone,
  invoices alone or both together may match, because one purchase often has both. Tests: `BeforeSigningTests`.
  Before: The expense line keeps its own `actual_amount` and `actual_currency` (used for payout by
  `Expense.payout_value`), and the receipts now carry totals too. They can disagree.
  - *Suggestion:* needs a decision on which is the truth. Recommended: the expense's actual cost stays what the
    requester types and finance pays on; the receipt totals are evidence. Show a warning (not a block) on the form
    when the receipts linked to a line, in that line's currency, add up to something other than its actual cost.
    Never add receipts in different currencies together.

- [x] ~~**T2: One form: expense lines with their receipts.**~~ Done: one page at `/requests/<pk>/actuals/` with
  `ExpenseActualFormSet` and one flat `ReceiptFormSet`. The actual cost may stay empty while saving, so receipts can
  be added early; signing and submitting still need it. Tests: `CostsAndReceiptsTests`.
  Before: Replace the separate actuals page and upload card with one page. Under each approved expense line: its
  actual amount and currency, then its receipts, each with file, kind (receipt or invoice), merchant, date, category,
  currency and total, and "add another receipt".
  - *Suggestion:* a formset of expense forms with a nested formset of receipt forms, or one flat receipt formset with
    an expense dropdown (simpler, and lets a receipt be added without first picking a line). Keep the existing
    multi-file row pattern from `request_document_upload`, the 10 MB limit, extension and signature checks in
    `DocumentUploadForm`, and the rule that only the requester can change these while the state is ACCEPTED. Save in
    one transaction so a bad row saves nothing, as the upload view does now.

- [x] ~~**T3: Write `label_values` from the fields, with one set of rules.**~~ Done: `ReceiptForm` checks the values
  and `receipts.format_pairs` writes them. The category is not asked for: it is the linked cost line's, unless the
  receipt's own labels name one. Tests: `PairWritingTests`, `CostsAndReceiptsTests`.
  Before: The form's fields become the `Label: value` lines, with the labels the summary expects: `Merchant`, `Date`,
  `Category`, `Currency`, `Total`. Extra labels stay possible for other values.
  - *Suggestion:* put the validation next to the parsing in `tsp/services/receipts.py` (`parse_pairs`,
    `parse_total`, the currency pattern) and call it from the form's `clean`, so the form and the CSV can never
    disagree about what is valid. Reject, do not repair: a missing or invalid currency or total is an error on the
    form, not a guess. Keep labels ASCII.

- [x] ~~**T4: Set `Document.expense` from the form, and say what an unlinked receipt means.**~~ Done: an optional "For
  which cost" list of this request's approved lines, checked on the server.
  Before: A receipt may back one line, or none (a general receipt).
  - *Suggestion:* the dropdown lists only this request's approved lines, validated server side. Leave it optional and
    keep "cost not linked" in the caption for receipts with no line. Check the foreign key on submit so a tampered
    value from another request is refused.

- [x] ~~**T5: Edit and delete existing receipts.**~~ Done in the same form. Old receipts stay flagged until a person
  fills them in, and the request page names them. `request_document_delete` stays for the documents table.
  Before: Requesters need to correct a value or a link after upload, and receipts already uploaded have no values.
  - *Suggestion:* the same form shows existing receipts with their values and link and lets the requester change them
    or delete them (`request_document_delete` stays, or moves into the form). Do not backfill values from file
    contents or guess currencies: existing receipts stay flagged until a person fills them in. Say so on the
    request page.

- [x] ~~**T6: Void the signature on every change that alters the PDF.**~~ Done: any change in the form voids it, and
  saving without a change keeps it. Tests: `AgreementTests`.
  Before: Changing a total, currency, link or file, adding or removing a receipt, all change the agreement. Adding and
  removing files already voids it; the new form has to do the same for the values and links.
  - *Suggestion:* call `agreement.void(travel_request, request.user)` when the form `has_changed()`, with the same
    message as `request_actuals` ("You changed the costs, so the agreement needs signing again"). Add to the existing
    void tests: a changed `label_values` voids, and an unchanged save keeps the signature.

- [x] ~~**T7: Decide whether flagged receipts block signing.**~~ Done, as recommended: signing waits until every
  receipt has a usable currency and total (`receipts.incomplete`). Everything else only warns.
  Before: Today a requester can sign with receipts that are flagged, skipped or not linked. The PDF and the signing
  page say so, but nothing stops it.
  - *Suggestion:* needs a decision. Options: allow it (current behaviour, the flags are on the record); block
    signing while any receipt has a flag; or block only on missing or invalid total or currency. Recommended: block
    on invalid or missing values, which the form now lets people fix, and only warn on skipped scans and shrunk
    receipts.

- [x] ~~**T8: Show the receipt problems before the signing step.**~~ Done: `receipts.to_check`, shown in the form and
  beside the sign button. It reads the files but builds no PDF, and leaves out what the requester cannot change.
  Before: The notes are only visible on the signing page.
  - *Suggestion:* show the same `Report.lines()` under the combined form and on the request page next to the
    "Review and sign agreement" button, so problems are fixed before reaching the signing page. Reuse
    `agreement.render_with_report`; consider caching, as each render redraws every page.

- [x] ~~**T9: Retention and privacy for the new data.**~~ Done: `archive_event --delete-files` clears `label_values`
  once they are in the archive's `manifest.csv`, and the privacy policy names the new data. Tests: `ArchiveTests`.
  Before: Merchant, date and amounts per receipt are personal data, and `receipts.csv` is a second copy of them.
  - *Suggestion:* clear `label_values` and delete the `receipt_data` documents when an event is archived, together
    with the receipts themselves (see [legal-documents](legal-documents.md) T4), and mention receipt values and the
    CSV in `templates/legal/privacy.md`. Both stay behind `document_download`; never add a route that serves them.

- [x] ~~**T10: Remove the old paths, update wording, tests and docs.**~~ Done: the upload card is gone and
  `/requests/<pk>/documents/` leads to the form.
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
