# Marvin: notes for Claude Code

Marvin is a travel support programme for the Geeko Foundation. See `README.md` for setup and
`CONTRIBUTING.md` for how changes are made. These are the rules to follow on every task.

## Payments stay behind the plug-in layer

Marvin must work with banks other than Wise.

- Payment features go through `PaymentGateway` and `PayableAdapter` (`payments/base.py`), loaded
  from `settings.PAYMENTS_GATEWAYS` by `payments/registry.py`.
- Wise-only logic (recipient setup and verification, account types, balance checks, CSV batches,
  webhooks) belongs in the Wise modules: `payments/gateways/wise*.py` and
  `profile/services/wise_*.py`. Do not put it in `tsp/views.py`, `tsp/models.py` or templates, and do
  not test for Wise by name in shared code. Ask a gateway or provider instead.
- Some Wise logic is already in shared code. Do not add to it. Move it out when you are already
  changing that code, and say so.
- A Wise feature must never become a requirement for every provider, and no Wise behaviour may be
  lost. The plan is in `todo/pluggable-bank-providers.md`.

## Other things easy to get wrong

- **Request references** are `TSR-001000`, built from `request_type` and `number`
  (`TravelRequest.reference`), not from the primary key. Never build a reference from `pk`. URLs
  still use the pk.
- **Uploaded receipts are private.** They live under `MEDIA_ROOT/events/<event>/<request>/` and are
  never served directly (Apache and `MEDIA_URL` must not expose them). They leave only through
  `document_download`, which checks `can_open_documents`. Do not add a route or alias that serves them.
- **Migrations** must work on databases that already have rows, and CI runs PostgreSQL as well as
  SQLite. Commit migration files with the model change.
- Run what CI runs before saying a change is done: `manage.py check`,
  `makemigrations tsp profile payments --check --dry-run`, and `manage.py test`.
- Todo documents live in `todo/`, kept in step with `todo/index.md` (see the `todo-docs` skill).
