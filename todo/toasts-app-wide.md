# TODO: Use toasts across the app

Status: the toast component is built (see `todo/accommodation-chat.md`). This lists where
else to use it. Nothing here is built yet.

## What exists

- `templates/partials/toasts.html`: the stack (DaisyUI `toast toast-top toast-end`) and
  the server-rendered Django messages.
- `static/js/toast.js`: `marvinToast(level, text)`, with `level` one of `info`, `success`,
  `warning`, `error`. Success and info hide after about 6s. Warnings and errors stay until
  dismissed.
- Included in `templates/base.html` for signed-in pages only.

## Where toasts already work

- Every template that extends `base.html` while signed in.
- All existing `messages.success/error/warning/info(...)` calls (about 97 across `tsp`,
  `profile`, `payments` and `chat`) now show as toasts with no further change.
- Any script can call `marvinToast(...)`.

## Where they do not work

- [ ] **Sign-up wizard** (`templates/tsp/signup/wizard_base.html`): has its own inline
      message loop, and its users are not signed in.
- [ ] **Login page** (`templates/tsp/login.html`): own inline alerts.
- [ ] **Error pages** (`403.html`, `404.html`, `500.html`, `errors/layout.html`).
- [ ] **Hotel pages** (`chat/templates/chat/hotel_base.html`): standalone. The stack is
      self-contained, so including `partials/toasts.html` and `toast.js` is enough.

Care for the signed-out pages: `base.html` only renders the stack when signed in, because
the wizard and login already loop over `messages`. Showing both would duplicate each
message. Move those pages to the stack and drop their own loops in the same change.

## Places to add toasts

- [ ] **Push-alert toggle** (`static/js/alerts.js`): "Alerts turned on", or why the
      browser blocked them. Today it only changes a line of text on the dashboard prompt.
- [ ] **Dashboard live refresh (htmx):** the organiser and finance panels poll every 15s and
      fail silently. Add an `htmx:responseError` / `htmx:sendError` handler that raises a
      "Couldn't refresh, will retry" toast (warning), and clear it on the next success. Also
      an info toast when a new request arrives.
- [ ] **Payments status** (`templates/payments/_status.html`): a payment moving to sent or
      failed while someone watches the page.
- [ ] **Form submit protection** (`static/js/submit-once.js`): an "Already sending…" notice.
- [ ] **Wise bank setup progress** (`signup/banking_progress.html`): step-by-step info
      toasts.

## Keep inline

Alerts that describe a state that stays true should not become toasts, because a toast
disappears:

- "Action needed on N requests" (`tsp/dashboard/_requester.html`)
- "of the advance has to be paid back" (`tsp/requests/detail.html`)
- Field-level and form validation errors
- Paid / sending banners on a request
- Any alert the user must act on before continuing

## Behaviour to be aware of

- Success and info messages vanish after about six seconds. Check any screen where someone
  has to read a long message, and use `warning` or `error` (sticky) for those.
- Django's message tag `debug` maps to `info`.
- Toasts are in the live region: errors use `role="alert"`, the rest `role="status"`.
  Keep `#announcer` in `base.html` for the existing live updates (`static/js/live.js`).
- The stack is hidden when printing (`no-print`).

## Suggested order

1. `alerts.js` and the htmx failure handler (small, visible, no template churn).
2. Add the stack to the hotel pages so their errors match.
3. Payments status and submit-once.
4. Sign-up wizard, login and error pages together, removing their own message loops.

## Checks when building

- [ ] A test that each toast-using view renders the stack once (no duplicates).
- [ ] Rebuild the CSS (`css_build/README.md`) after adding classes in templates or JS.
- [ ] Check keyboard dismissal and a screen reader pass on at least the error toast.
