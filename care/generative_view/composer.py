import logging

from care.generative_view.providers import get_provider
from care.generative_view.providers.base import ComposeInput, Provider, ProviderError
from care.generative_view.schema import (
    AnswerInvalidError,
    build_envelope_schema,
    validate_answer,
)
from care.generative_view.spec import (
    ComposeRequestSpec,
    ComposeResponseSpec,
    Outcome,
)

logger = logging.getLogger(__name__)


class ComposeFailedError(Exception):
    """No acceptable answer came back. `reason` is a short machine-readable code."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _checked_previous(previous: dict | None, envelope: dict) -> dict | None:
    """
    The recipe on screen, if it still fits the contract. One that does not
    (an old tab, a hand-made request) is left out: the request starts afresh.
    """
    if previous is None:
        return None
    try:
        answer = {"outcome": Outcome.view.value, "recipe": previous}
        return validate_answer(answer, envelope)["recipe"]
    except AnswerInvalidError:
        return None


def compose(
    spec: ComposeRequestSpec, provider: Provider | None = None
) -> ComposeResponseSpec:
    """
    Ask the provider for a recipe and check it. A model gets one chance to
    correct an answer that fails the check; nothing unchecked is returned.
    """
    provider = provider or get_provider()
    envelope = build_envelope_schema(spec.recipe_schema)
    data = ComposeInput(
        request=spec.request,
        menu=spec.menu,
        previous=_checked_previous(spec.previous, envelope),
        envelope=envelope,
    )
    try:
        answer = provider.compose(data)
        try:
            checked = validate_answer(answer, envelope)
        except AnswerInvalidError as error:
            logger.info(
                "generative_view: answer rejected at %s, asking again",
                ", ".join(error.places),
            )
            checked = validate_answer(
                provider.repair(data, answer, error.errors), envelope
            )
    except ProviderError as error:
        logger.warning("generative_view: provider failed: %s", error.detail)
        raise ComposeFailedError("provider_unavailable") from error
    except AnswerInvalidError as error:
        logger.warning(
            "generative_view: answer rejected twice, at %s", ", ".join(error.places)
        )
        raise ComposeFailedError("invalid_answer") from error
    return ComposeResponseSpec(
        outcome=checked["outcome"],
        recipe=checked["recipe"],
        provider=provider.name,
        model=provider.model,
    )
