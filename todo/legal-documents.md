# TODO: Terms and Privacy Policy

Status: templates drafted, not yet served; chat message deletion not built. Updated 2026-12-06.

## Context

`templates/legal/terms.md` and `templates/legal/privacy.md` were adapted from i-layer Limited's ReBind Studio
documents. They are markdown with Django template variables (`app_name`, `org_name`, `app_tagline`, `policy_url`,
`source_url`). Anything unknown is a bracketed `[placeholder]`. They link to `/terms/` and `/privacy/`, which do not
exist yet.

The privacy policy and terms (section 7.3) promise that accommodation chat messages are deleted after the event,
once all payments for it are completed. The code does not do that yet: `chat.Message` and `chat.Room` use
`on_delete=PROTECT` and no command removes messages (`chat/models.py`, `chat/management/commands/lodging_housekeeping.py`).

## Tasks

- [ ] **T1: Delete chat messages after the event once payments are complete.** The legal documents say this
  happens, so it must.
  - *Suggestion:* add a step to `run_housekeeping` in `chat/services.py` (the hourly command). For each room whose
    `event.end_date` has passed and whose event has no request in `submitted_for_payment` with an unsettled payment
    (use `SETTLED_PAYMENT_STATUSES` in `tsp/models.py`), delete its `Message` rows. Keep the `Room` row, or delete
    it too after deciding T4. Add a test, and make the admin's read-only message log allow this path.

- [ ] **T2: Serve the documents at `/terms/` and `/privacy/`.** Render each template, convert markdown to HTML, and
  show it in the base layout, public (no sign-in).
  - *Suggestion:* add a markdown library to `pyproject.toml`, a small view in `tsp/views` using `render_to_string`
    then the converter, two routes in `tsp/urls.py`, and links in `templates/includes/leftnav.html`, the sign-up
    wizard and the login page. Escape nothing twice: the templates are trusted, so render with the converter only.

- [ ] **T3: Fill in the placeholders.** Legal form, registered address, contact email, effective date, governing
  law, jurisdiction, liability cap, hosting and email providers, retention periods, data protection authority.
  - *Suggestion:* grep for `` `[ `` in `templates/legal`. A lawyer should review the liability cap and the
    lawful bases. If forks should set them, move the values to `BRAND_*` settings and the context processor in
    `marvin/branding.py`.

- [ ] **T4: Decide retention for room records and hotel inquiries.** Members, opt-outs, poll picks and hotel
  contact emails have no deletion rule yet.
  - *Suggestion:* none yet, needs a decision on how long to keep them; then delete them in the same housekeeping
    step as T1 and fill in the privacy policy's retention list.

- [ ] **T5: Record which version of the terms a user accepted.** The original policy mentioned this; Marvin does not
  store it. The signed form only says "I agree to the program terms and conditions".
  - *Suggestion:* add `terms_version` and `terms_accepted_at` to `UserProfile`, ask at sign-up
    (`templates/tsp/requests/signed_form.html` or the wizard), and re-ask when the version changes. Then mention it
    in the privacy policy again.

## Suggested order

T2 and T1 first (the documents describe behaviour and pages that must exist), then T3 and T4 with a lawyer, T5 last.
