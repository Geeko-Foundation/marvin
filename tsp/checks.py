"""Checks run by `manage.py check --deploy`, so deploy.sh stops before an update that could not work."""

from django.core.checks import Error, Tags, register


@register(Tags.security, deploy=True)
def agreements_can_be_sealed(app_configs, **kwargs):
    """Without a working key nobody can sign the agreement, so nobody can submit a claim."""
    from tsp.services import agreement

    try:
        agreement._signer()
    except Exception as exc:
        return [Error(
            f'Agreements cannot be sealed, so nobody can submit a claim: {exc}',
            hint='Run `python manage.py make_signing_cert` and add its two lines to .env.',
            id='tsp.E001',
        )]
    return []
