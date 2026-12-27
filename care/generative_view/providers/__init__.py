from django.conf import settings

from care.generative_view.providers.base import Provider
from care.generative_view.providers.openai_compatible import OpenAICompatibleProvider
from care.generative_view.providers.simulated import SimulatedProvider

PROVIDER_AUTO = "auto"
PROVIDER_SIMULATED = "simulated"
PROVIDER_OPENAI_COMPATIBLE = "openai_compatible"


def get_provider() -> Provider:
    """
    The provider the settings select. "auto" calls a model when a key is set
    and simulates otherwise, so a fresh checkout works without a key.
    """
    choice = settings.GENERATIVE_VIEW_PROVIDER
    has_key = bool(settings.GENERATIVE_VIEW_API_KEY)
    if choice == PROVIDER_SIMULATED or (choice == PROVIDER_AUTO and not has_key):
        return SimulatedProvider()
    return OpenAICompatibleProvider(
        api_key=settings.GENERATIVE_VIEW_API_KEY,
        api_base=settings.GENERATIVE_VIEW_API_BASE,
        model=settings.GENERATIVE_VIEW_MODEL,
        timeout=settings.GENERATIVE_VIEW_TIMEOUT_SECONDS,
        response_format=settings.GENERATIVE_VIEW_RESPONSE_FORMAT,
    )
