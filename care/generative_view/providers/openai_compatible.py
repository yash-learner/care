"""
A provider for any service that speaks the OpenAI chat-completions format:
OpenAI itself, or a self-hosted model behind a compatible server.
"""

import json
import logging
from typing import Any

import requests

from care.generative_view.prompt import build_messages
from care.generative_view.providers.base import ComposeInput, Provider, ProviderError
from care.generative_view.schema import StrictSchemaUnsupportedError, to_strict_schema
from care.generative_view.spec import Outcome

logger = logging.getLogger(__name__)

HTTP_OK = 200
HTTP_BAD_REQUEST = 400

# How the answer's shape is given to the provider.
FORMAT_JSON_SCHEMA = "json_schema"  # strict structured output
FORMAT_JSON_OBJECT = "json_object"  # plain JSON mode; the schema goes in the prompt
FORMAT_AUTO = "auto"  # strict first; plain JSON if the provider rejects it

# Which format a provider accepted after it rejected a better one, so later
# requests skip the attempts that fail. Kept per process.
_ACCEPTED_FORMAT: dict[tuple[str, str, str], int] = {}


MAX_REASON_CHARS = 300


def _rejection_reason(response: requests.Response) -> str:
    """Why the provider refused a request, in its own words, cut short."""
    try:
        error = response.json().get("error")
    except (ValueError, AttributeError):
        return "no reason given"
    message = error.get("message") if isinstance(error, dict) else error
    return str(message or "no reason given")[:MAX_REASON_CHARS]


class OpenAICompatibleProvider(Provider):
    name = "openai_compatible"

    def __init__(
        self,
        *,
        api_key: str,
        api_base: str,
        model: str,
        timeout: float,
        response_format: str = FORMAT_AUTO,
    ):
        self.api_key = api_key
        self.api_base = api_base.rstrip("/")
        self.model = model
        self.timeout = timeout
        self.response_format = response_format

    def compose(self, data: ComposeInput) -> Any:
        return self._ask(data, extra_messages=[])

    def repair(self, data: ComposeInput, answer: Any, errors: list[str]) -> Any:
        return self._ask(
            data,
            extra_messages=[
                {"role": "assistant", "content": json.dumps(answer)},
                {
                    "role": "user",
                    "content": (
                        "That JSON was rejected: "
                        + "; ".join(errors)
                        + ". Answer again with one corrected JSON object."
                    ),
                },
            ],
        )

    def _ask(self, data: ComposeInput, extra_messages: list[dict[str, str]]) -> Any:
        formats = self._formats(data.envelope)
        # Start from the format this provider took last time.
        memo_key = (self.api_base, self.model, self.response_format)
        first = min(_ACCEPTED_FORMAT.get(memo_key, 0), len(formats) - 1)
        for index in range(first, len(formats)):
            response = self._post(data, extra_messages, formats[index])
            is_last = index == len(formats) - 1
            if response.status_code == HTTP_BAD_REQUEST and not is_last:
                # The provider, or this model, does not take this format. Its
                # reason is about the request's shape, so it is safe to log,
                # and without it the fall back would go unnoticed.
                logger.warning(
                    "generative_view: answer format %s rejected, trying a simpler "
                    "one: %s",
                    index,
                    _rejection_reason(response),
                )
                continue
            if response.status_code == HTTP_OK and index > first:
                _ACCEPTED_FORMAT[memo_key] = index
            return self._read(response)
        msg = "No answer format to try"  # unreachable: `formats` is never empty
        raise ProviderError(msg)

    def _formats(self, envelope: dict[str, Any]) -> list[dict[str, Any]]:
        """
        The answer formats to try, best first: strict output with size limits
        (the answer cannot break them), strict output without them, and plain
        JSON with the schema in the prompt.
        """
        plain = {"type": FORMAT_JSON_OBJECT}
        if self.response_format == FORMAT_JSON_OBJECT:
            return [plain]
        try:
            strict = [
                {
                    "type": FORMAT_JSON_SCHEMA,
                    "json_schema": {
                        "name": "generated_view",
                        "strict": True,
                        "schema": to_strict_schema(envelope, limits=limits),
                    },
                }
                for limits in (True, False)
            ]
        except StrictSchemaUnsupportedError:
            if self.response_format == FORMAT_JSON_SCHEMA:
                raise ProviderError(
                    "The recipe schema cannot be sent as strict output"
                ) from None
            return [plain]
        return (
            strict if self.response_format == FORMAT_JSON_SCHEMA else [*strict, plain]
        )

    def _post(
        self,
        data: ComposeInput,
        extra_messages: list[dict[str, str]],
        response_format: dict[str, Any],
    ) -> requests.Response:
        messages = build_messages(
            request=data.request,
            menu=data.menu,
            previous=data.previous,
            envelope=data.envelope,
            include_schema=response_format["type"] == FORMAT_JSON_OBJECT,
        )
        try:
            return requests.post(
                f"{self.api_base}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": self.model,
                    "messages": [*messages, *extra_messages],
                    "response_format": response_format,
                },
                timeout=self.timeout,
            )
        except requests.Timeout as error:
            raise ProviderError("The provider timed out") from error
        except requests.RequestException as error:
            detail = f"The provider is unreachable: {type(error).__name__}"
            raise ProviderError(detail) from error

    def _read(self, response: requests.Response) -> Any:
        if response.status_code != HTTP_OK:
            detail = (
                f"The provider answered {response.status_code}: {response.text[:300]}"
            )
            raise ProviderError(detail, status=response.status_code)
        try:
            body = response.json()
            message = body["choices"][0]["message"]
        except (ValueError, KeyError, IndexError, TypeError) as error:
            raise ProviderError("The provider's answer has no message") from error
        _log_usage(body)
        # A model that declines says so here instead of writing content.
        if isinstance(message, dict) and message.get("refusal"):
            return {"outcome": Outcome.unrelated.value, "recipe": None}
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise ProviderError("The provider's answer is empty")
        try:
            return json.loads(_strip_fence(content))
        except ValueError as error:
            raise ProviderError("The provider's answer is not JSON") from error


def _log_usage(body: Any) -> None:
    """How much text went in and came out, to keep an eye on the cost."""
    usage = body.get("usage") if isinstance(body, dict) else None
    if not isinstance(usage, dict):
        return
    details = usage.get("prompt_tokens_details")
    cached = details.get("cached_tokens") if isinstance(details, dict) else None
    logger.info(
        "generative_view: tokens in=%s (reused=%s) out=%s",
        usage.get("prompt_tokens"),
        cached,
        usage.get("completion_tokens"),
    )


def _strip_fence(content: str) -> str:
    """Some models wrap JSON in a Markdown code fence in plain JSON mode."""
    text = content.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        text = text.rsplit("```", 1)[0]
    return text.strip()
