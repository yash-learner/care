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
        strict = None
        if self.response_format in {FORMAT_AUTO, FORMAT_JSON_SCHEMA}:
            try:
                strict = to_strict_schema(data.envelope)
            except StrictSchemaUnsupportedError:
                if self.response_format == FORMAT_JSON_SCHEMA:
                    raise ProviderError(
                        "The recipe schema cannot be sent as strict output"
                    ) from None

        if strict is not None:
            response = self._post(
                data,
                extra_messages,
                {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "generated_view",
                        "strict": True,
                        "schema": strict,
                    },
                },
            )
            rejected = response.status_code == HTTP_BAD_REQUEST
            if not (rejected and self.response_format == FORMAT_AUTO):
                return self._read(response)
            # The provider, or this model, does not take this schema strictly.
            logger.info(
                "generative_view: strict output rejected, retrying in JSON mode"
            )
        return self._read(self._post(data, extra_messages, {"type": "json_object"}))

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
            include_schema=response_format["type"] == "json_object",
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
            message = response.json()["choices"][0]["message"]
        except (ValueError, KeyError, IndexError, TypeError) as error:
            raise ProviderError("The provider's answer has no message") from error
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


def _strip_fence(content: str) -> str:
    """Some models wrap JSON in a Markdown code fence in plain JSON mode."""
    text = content.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        text = text.rsplit("```", 1)[0]
    return text.strip()
