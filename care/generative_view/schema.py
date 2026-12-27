"""
JSON Schema helpers for the composer's answer.

The frontend sends the schema of a recipe. The composer wraps it in an
"envelope" (outcome + recipe), asks the provider for JSON of that shape, and
checks the answer here before it leaves the server.
"""

import copy
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from referencing import Registry

from care.generative_view.spec import Outcome

# Keywords a "strict" structured-output schema may carry. Everything else
# (length and count limits, patterns, defaults) is dropped for the provider and
# enforced by `validate_answer` instead.
STRICT_KEYWORDS = frozenset(
    {
        "type",
        "properties",
        "required",
        "additionalProperties",
        "items",
        "enum",
        "anyOf",
        "$ref",
        "$defs",
        "description",
    }
)
# Keywords with no strict equivalent. A schema that needs them is sent in
# plain JSON mode instead.
UNSUPPORTED_IN_STRICT = frozenset(
    {
        "allOf",
        "not",
        "if",
        "then",
        "else",
        "prefixItems",
        "patternProperties",
        "dependentSchemas",
        "dependentRequired",
        "contains",
        "unevaluatedProperties",
        "unevaluatedItems",
    }
)
# Dropped before validating: a pattern from the client would run as a regular
# expression on the server, and the frontend checks the recipe again anyway.
UNSAFE_VALIDATION_KEYWORDS = frozenset({"pattern", "format"})

MAX_SCHEMA_DEPTH = 40


class RecipeSchemaError(ValueError):
    """The recipe schema from the client cannot be used."""


class StrictSchemaUnsupportedError(ValueError):
    """The schema uses a keyword that strict structured output cannot express."""


class AnswerInvalidError(ValueError):
    """The provider's answer does not match the envelope."""

    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


# Keywords whose value maps names to schemas, holds one schema, or lists schemas.
_NAMED_SCHEMAS = frozenset(
    {"properties", "$defs", "patternProperties", "dependentSchemas"}
)
_ONE_SCHEMA = frozenset(
    {
        "items",
        "additionalProperties",
        "not",
        "if",
        "then",
        "else",
        "contains",
        "propertyNames",
        "unevaluatedItems",
        "unevaluatedProperties",
    }
)
_SCHEMA_LIST = frozenset({"anyOf", "oneOf", "allOf", "prefixItems"})


def _transform(schema: Any, visit, depth: int = 0) -> Any:
    """
    Rebuild a schema bottom-up, passing every schema object through `visit`.
    Property names and enum values are data, not schemas: they are kept as is.
    """
    if depth > MAX_SCHEMA_DEPTH:
        msg = "The recipe schema is nested too deeply"
        raise RecipeSchemaError(msg)
    if not isinstance(schema, dict):
        return schema
    result: dict[str, Any] = {}
    for key, value in schema.items():
        if key in _NAMED_SCHEMAS and isinstance(value, dict):
            result[key] = {
                name: _transform(item, visit, depth + 1) for name, item in value.items()
            }
        elif key in _ONE_SCHEMA:
            result[key] = _transform(value, visit, depth + 1)
        elif key in _SCHEMA_LIST and isinstance(value, list):
            result[key] = [_transform(item, visit, depth + 1) for item in value]
        else:
            result[key] = value
    return visit(result)


def _safe_for_validation(node: dict) -> dict:
    """Only references inside the document, and no client-supplied patterns."""
    for key in ("$ref", "$dynamicRef"):
        if key in node and not (
            isinstance(node[key], str) and node[key].startswith("#")
        ):
            msg = "The recipe schema may only reference itself"
            raise RecipeSchemaError(msg)
    for key in ("$id", "$anchor", "$dynamicAnchor"):
        if key in node:
            msg = f"The recipe schema may not use {key}"
            raise RecipeSchemaError(msg)
    return {
        key: value
        for key, value in node.items()
        if key not in UNSAFE_VALIDATION_KEYWORDS
    }


def build_envelope_schema(recipe_schema: dict[str, Any]) -> dict[str, Any]:
    """
    The schema of a whole answer: an outcome, and a recipe when the outcome is
    a view. `$defs` move to the root so the recipe's own references resolve.
    """
    if not isinstance(recipe_schema, dict) or recipe_schema.get("type") != "object":
        msg = "The recipe schema must describe an object"
        raise RecipeSchemaError(msg)
    recipe = _transform(copy.deepcopy(recipe_schema), _safe_for_validation)
    recipe.pop("$schema", None)
    defs = recipe.pop("$defs", None)
    envelope: dict[str, Any] = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "additionalProperties": False,
        "required": ["outcome", "recipe"],
        "properties": {
            "outcome": {"type": "string", "enum": [item.value for item in Outcome]},
            "recipe": {"anyOf": [recipe, {"type": "null"}]},
        },
    }
    if defs:
        envelope["$defs"] = defs
    try:
        Draft202012Validator.check_schema(envelope)
    except SchemaError as error:
        msg = f"The recipe schema is not a valid JSON Schema: {error.message}"
        raise RecipeSchemaError(msg) from error
    return envelope


def to_strict_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """
    The same shape in the subset that strict structured output accepts: every
    property required (optional ones may be null instead), no extra
    properties, and only the keywords in `STRICT_KEYWORDS`.
    """

    def visit(node: dict) -> dict:
        unsupported = UNSUPPORTED_IN_STRICT.intersection(node)
        if unsupported:
            msg = f"Strict output cannot express: {', '.join(sorted(unsupported))}"
            raise StrictSchemaUnsupportedError(msg)
        if "oneOf" in node:
            node = {**node, "anyOf": [*node.get("anyOf", []), *node["oneOf"]]}
        if "const" in node:
            # The same rule as a one-value enum, which every provider takes.
            node = {**node, "enum": [node["const"]]}
        properties = node.get("properties")
        if isinstance(properties, dict):
            required = set(node.get("required", []))
            node = {
                **node,
                "properties": {
                    name: value if name in required else _nullable(value)
                    for name, value in properties.items()
                },
                "required": list(properties),
                "additionalProperties": False,
            }
        elif node.get("type") == "object":
            node = {
                **node,
                "properties": {},
                "required": [],
                "additionalProperties": False,
            }
        return {key: value for key, value in node.items() if key in STRICT_KEYWORDS}

    return _transform(copy.deepcopy(schema), visit)


def _nullable(schema: Any) -> Any:
    if not isinstance(schema, dict):
        return schema
    options = schema.get("anyOf")
    if isinstance(options, list):
        if any(
            isinstance(item, dict) and item.get("type") == "null" for item in options
        ):
            return schema
        return {**schema, "anyOf": [*options, {"type": "null"}]}
    return {"anyOf": [schema, {"type": "null"}]}


def prune_nulls(value: Any) -> Any:
    """
    Drop object keys whose value is null. Strict output sends null for an
    optional key it leaves out; the recipe schema expects the key to be absent.
    """
    if isinstance(value, dict):
        return {
            key: prune_nulls(item) for key, item in value.items() if item is not None
        }
    if isinstance(value, list):
        return [prune_nulls(item) for item in value]
    return value


def normalize_answer(answer: Any) -> Any:
    """Prune nulls inside the recipe, keeping `recipe: null` itself."""
    if not isinstance(answer, dict):
        return answer
    recipe = answer.get("recipe")
    return {**answer, "recipe": prune_nulls(recipe) if recipe is not None else None}


def validate_answer(answer: Any, envelope: dict[str, Any]) -> dict[str, Any]:
    """Return the answer if it matches the envelope; else raise with reasons."""
    answer = normalize_answer(answer)
    # An explicit, empty registry: a reference is never fetched over the network.
    validator = Draft202012Validator(envelope, registry=Registry())
    errors = sorted(validator.iter_errors(answer), key=lambda error: list(error.path))
    if errors:
        raise AnswerInvalidError(
            [
                f"{'/'.join(str(part) for part in error.absolute_path) or '(root)'}: "
                f"{error.message[:200]}"
                for error in errors[:5]
            ]
        )
    is_view = answer["outcome"] == Outcome.view.value
    if is_view and answer["recipe"] is None:
        raise AnswerInvalidError(['recipe: required when the outcome is "view"'])
    if not is_view:
        answer = {**answer, "recipe": None}
    return answer
