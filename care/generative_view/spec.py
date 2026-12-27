import json
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

MAX_REQUEST_CHARS = 500
MAX_MENU_BYTES = 64_000
MAX_SCHEMA_BYTES = 128_000
MAX_PREVIOUS_BYTES = 32_000


class Outcome(StrEnum):
    """What the composer decided to do with a request."""

    view = "view"
    # The request asks CARE to do something (order, prescribe, edit, ...).
    action_request = "action_request"
    # The request is not about viewing this encounter.
    unrelated = "unrelated"
    # Nothing on the menu matches the request.
    unclear = "unclear"


def _json_size(value: Any) -> int:
    return len(json.dumps(value, separators=(",", ":")).encode())


class ComposeRequestSpec(BaseModel):
    """
    The body of a compose call. It carries no patient or encounter id: the
    composer only arranges blocks, and never reads clinical data.
    """

    model_config = ConfigDict(extra="forbid")

    request: str
    # What the frontend can draw: widgets, readings, data sources and bricks.
    menu: dict[str, Any]
    # The JSON Schema (draft 2020-12) of a recipe built only from that menu.
    recipe_schema: dict[str, Any]
    # The recipe on screen, when the request refines it ("make the chart taller").
    previous: dict[str, Any] | None = None

    @field_validator("request")
    @classmethod
    def validate_request(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value:
            msg = "Describe the view you want"
            raise ValueError(msg)
        if len(value) > MAX_REQUEST_CHARS:
            msg = f"The request can have at most {MAX_REQUEST_CHARS} characters"
            raise ValueError(msg)
        return value

    @field_validator("menu")
    @classmethod
    def validate_menu(cls, value: dict) -> dict:
        if _json_size(value) > MAX_MENU_BYTES:
            msg = "The menu is too large"
            raise ValueError(msg)
        return value

    @field_validator("recipe_schema")
    @classmethod
    def validate_recipe_schema(cls, value: dict) -> dict:
        if _json_size(value) > MAX_SCHEMA_BYTES:
            msg = "The recipe schema is too large"
            raise ValueError(msg)
        return value

    @field_validator("previous")
    @classmethod
    def validate_previous(cls, value: dict | None) -> dict | None:
        if value is not None and _json_size(value) > MAX_PREVIOUS_BYTES:
            msg = "The previous recipe is too large"
            raise ValueError(msg)
        return value


class ComposeResponseSpec(BaseModel):
    outcome: Outcome
    recipe: dict[str, Any] | None = None
    # "simulated" when no model was called.
    provider: str
    model: str | None = None
