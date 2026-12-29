# TODO: Terms and Privacy Policy

Status: T1, T2 and T5 done; placeholders and retention (T3, T4) still open. Updated 2026-12-24.

## Context

`templates/legal/terms.md` and `templates/legal/privacy.md` were adapted from i-layer Limited's ReBind Studio
documents. They are markdown with Django template variables (`app_name`, `org_name`, `app_tagline`, `policy_url`,
`source_url`). Anything unknown is a bracketed `[placeholder]`. They link to `/terms/` and `/privacy/`, which do not
exist yet.

The privacy policy and terms (section 7.3) promise that accommodation chat messages are deleted after the event,
once all payments for it are completed. The code does not do that yet: `chat.Message` and `chat.Room` use
`on_delete=PROTECT` and no command removes messages (`chat/models.py`, `chat/management/commands/lodging_housekeeping.py`).

## Tasks

- [x] ~~**T1: Delete chat messages after the event once payments are complete.**~~ Done: `delete_finished_rooms` in
  `chat/services.py`, called by `run_housekeeping`. It waits until claims for the event have closed, and a request still in
  `submitted_for_payment` holds its event's rooms. Tests: `RoomRetentionTests`.
  - *Suggestion:* add a step to `run_housekeeping` in `chat/services.py` (the hourly command). For each room whose
    `event.end_date` has passed and whose event has no request in `submitted_for_payment` with an unsettled payment
    (use `SETTLED_PAYMENT_STATUSES` in `tsp/models.py`), delete its `Message` rows. Keep the `Room` row, or delete
    it too after deciding T4. Add a test, and make the admin's read-only message log allow this path.

- [x] ~~**T2: Serve the documents at `/terms/` and `/privacy/`.**~~ Done: `tsp.views.legal_page`, `templates/legal/page.html`,
  `markdown` added to `pyproject.toml`; linked from the page footer (every page, signed in or out). Tests: `tsp/test_legal.py`.
  - *Suggestion:* add a markdown library to `pyproject.toml`, a small view in `tsp/views` using `render_to_string`
    then the converter, two routes in `tsp/urls.py`, and links in `templates/includes/leftnav.html`, the sign-up
    wizard and the login page. Escape nothing twice: the templates are trusted, so render with the converter only.

- [ ] **T3: Fill in the placeholders.** Legal form, registered address, contact email, effective date, governing
  law, jurisdiction, liability cap, hosting and email providers, retention periods, data protection authority.
  - *Suggestion:* grep for `` `[ `` in `templates/legal`. A lawyer should review the liability cap and the
    lawful bases. If forks should set them, move the values to `BRAND_*` settings and the context processor in
    `marvin/branding.py`.

- [x] ~~**T4: Decide retention for room records and hotel inquiries.**~~ Done: rooms are deleted together with their
  messages, only the number of picks per hotel stays, and hotel inquiries are kept with the event. Members, opt-outs, poll picks and hotel
  contact emails have no deletion rule yet.
  - *Suggestion:* none yet, needs a decision on how long to keep them; then delete them in the same housekeeping
    step as T1 and fill in the privacy policy's retention list.

- [x] ~~**T5: Record which version of the terms a user accepted.**~~ Done: `terms_version` and `terms_accepted_at` on
  `UserProfile` (migration `0010`), a required checkbox on sign-up, and a gate in `RequesterOnboardingMiddleware` (`tsp/middleware.py`) that sends
  anyone on an older version to `/terms/accept/`. Raise `TERMS_VERSION` to ask everyone again. `TERMS_ENFORCED` is on in
  production only. The privacy policy mentions it. The signed form's wording is unchanged.
  - *Suggestion:* add `terms_version` and `terms_accepted_at` to `UserProfile`, ask at sign-up
    (`templates/tsp/requests/signed_form.html` or the wizard), and re-ask when the version changes. Then mention it
    in the privacy policy again.

## Suggested order

T2 and T1 first (the documents describe behaviour and pages that must exist), then T3 and T4 with a lawyer, T5 last.
