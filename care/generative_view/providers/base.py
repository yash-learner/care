from dataclasses import dataclass
from typing import Any


class ProviderError(Exception):
    """The provider could not answer. `detail` is safe to log, not to show."""

    def __init__(self, detail: str, *, status: int | None = None):
        super().__init__(detail)
        self.detail = detail
        self.status = status


@dataclass(frozen=True)
class ComposeInput:
    request: str
    menu: dict[str, Any]
    previous: dict[str, Any] | None
    # The JSON Schema of the whole answer (outcome + recipe).
    envelope: dict[str, Any]


class Provider:
    """Turns a request and a menu into an answer of the envelope's shape."""

    name: str = ""
    model: str | None = None

    def compose(self, data: ComposeInput) -> Any:
        raise NotImplementedError

    def repair(self, data: ComposeInput, answer: Any, errors: list[str]) -> Any:
        """A second try after an answer failed validation. Optional."""
        raise ProviderError("This provider cannot repair an answer")
