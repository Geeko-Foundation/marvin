"""Registry for funds providers, loaded from ``settings.FUNDS_PROVIDERS``."""

from __future__ import annotations

from django.conf import settings
from django.utils.module_loading import import_string

from funds.base import FundsProvider

_providers: dict[str, FundsProvider] = {}
_loaded = False


def register_provider(provider: FundsProvider) -> None:
    _providers[provider.provider_id] = provider


def load_providers() -> None:
    """Load providers from settings. Idempotent."""
    global _loaded
    if _loaded:
        return
    for path in getattr(settings, 'FUNDS_PROVIDERS', []):
        register_provider(import_string(path)())
    _loaded = True


def get_provider(provider_id: str) -> FundsProvider | None:
    load_providers()
    return _providers.get(provider_id)


def get_all_providers() -> list[FundsProvider]:
    load_providers()
    return list(_providers.values())


def reset() -> None:
    """Forget what was loaded. For tests that change ``FUNDS_PROVIDERS``."""
    global _loaded
    _providers.clear()
    _loaded = False
