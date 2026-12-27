"""
JSON Schema helpers for the composer's answer.

The frontend sends the schema of a recipe. The composer wraps it in an
"envelope" (outcome + recipe), asks the provider for JSON of that shape, and
checks the answer here before it leaves the server.
"""

import copy
import logging
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError
from referencing import Registry

from care.generative_view.spec import Outcome

# Keywords a "strict" structured-output schema may carry. Everything else
# (patterns, defaults) is dropped for the provider and enforced by
# `validate_answer` instead.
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
# Size limits. OpenAI takes them in strict output and mostly keeps to them. A
# provider that rejects them is sent the same schema without them:
# `to_strict_schema(..., limits=False)` words them in descriptions. An answer
# that still overshoots one is cut back by `validate_answer`.
LIMIT_KEYWORDS = frozenset(
    {"minItems", "maxItems", "minLength", "maxLength", "minimum", "maximum"}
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

logger = logging.getLogger(__name__)


class RecipeSchemaError(ValueError):
    """The recipe schema from the client cannot be used."""


class StrictSchemaUnsupportedError(ValueError):
    """The schema uses a keyword that strict structured output cannot express."""


class AnswerInvalidError(ValueError):
    """
    The provider's answer does not match the envelope. `errors` say what is
    wrong, for the model to correct. `places` name where and which rule, with
    no text from the answer, for logs.
    """

    def __init__(self, errors: list[str], places: list[str] | None = None):
        super().__init__("; ".join(errors))
        self.errors = errors
        self.places = places or []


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


def to_strict_schema(schema: dict[str, Any], *, limits: bool = True) -> dict[str, Any]:
    """
    The same shape in the subset that strict structured output accepts: every
    property required (optional ones may be null instead), no extra
    properties, and only the keywords in `STRICT_KEYWORDS`, plus the size
    limits when `limits` is set. Without it, a limit becomes a description.
    """
    kept = STRICT_KEYWORDS | LIMIT_KEYWORDS if limits else STRICT_KEYWORDS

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
        hint = "" if limits else _limit_hint(node)
        if hint:
            described = node.get("description")
            node = {**node, "description": f"{described} {hint}" if described else hint}
        return {key: value for key, value in node.items() if key in kept}

    return _transform(_inline_described_refs(copy.deepcopy(schema)), visit)


_REF_PREFIX = "#/$defs/"


def _inline_described_refs(schema: dict[str, Any]) -> dict[str, Any]:
    """
    Strict output refuses a `$ref` that has another keyword beside it, such as
    a description of its own. Such a reference is replaced by a copy of what
    it points to, with the extra keywords on top. A plain `$ref` is kept.
    """
    definitions = schema.get("$defs")
    if not isinstance(definitions, dict):
        return schema

    def resolve(node: Any, inlining: tuple[str, ...]) -> Any:
        if isinstance(node, list):
            return [resolve(item, inlining) for item in node]
        if not isinstance(node, dict):
            return node
        ref = node.get("$ref")
        if isinstance(ref, str) and len(node) > 1:
            name = ref.removeprefix(_REF_PREFIX)
            target = definitions.get(name) if ref.startswith(_REF_PREFIX) else None
            if not isinstance(target, dict) or name in inlining:
                # Nothing to copy, or it points back at itself: keep the bare
                # reference, which strict output accepts.
                return {"$ref": ref}
            extra = {key: value for key, value in node.items() if key != "$ref"}
            return resolve({**copy.deepcopy(target), **extra}, (*inlining, name))
        return {key: resolve(value, inlining) for key, value in node.items()}

    return resolve(schema, ())


def _limit_hint(node: dict) -> str:
    """A schema's size limits in words, such as "Limits: 1 to 6 items."."""
    parts = []
    for low, high, unit in (
        ("minItems", "maxItems", " items"),
        ("minLength", "maxLength", " characters"),
        ("minimum", "maximum", ""),
    ):
        least, most = node.get(low), node.get(high)
        if least is not None and most is not None:
            parts.append(f"{least} to {most}{unit}")
        elif most is not None:
            parts.append(f"at most {most}{unit}")
        elif least is not None:
            parts.append(f"at least {least}{unit}")
    return f"Limits: {', '.join(parts)}." if parts else ""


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


# Clear wording for a broken size limit. The default message repeats the whole
# value, which hides the reason.
_SIZE_REASONS = {
    "maxItems": "too many items ({size}), at most {limit} allowed",
    "minItems": "too few items ({size}), at least {limit} needed",
    "maxLength": "too long ({size} characters), at most {limit} allowed",
    "minLength": "too short ({size} characters), at least {limit} needed",
    "maximum": "too high ({value}), at most {limit} allowed",
    "minimum": "too low ({value}), at least {limit} needed",
}
_ONE_OF_MANY = frozenset({"anyOf", "oneOf"})
MAX_REASONS = 5


def _aimed_options(error: ValidationError) -> list[list[ValidationError]]:
    """
    The complaints of each option the value was aiming at, for a value that
    fits none of several options. An option with another fixed marker (`kind`,
    `source`) or another type was not the aim.
    """
    options: dict[Any, list[ValidationError]] = {}
    for sub in error.context or []:
        options.setdefault(sub.relative_schema_path[0], []).append(sub)
    return [
        errors
        for errors in options.values()
        if not any(_is_other_option(sub) for sub in errors)
    ]


def _is_other_option(error: ValidationError) -> bool:
    """True when the error says the value is a different option altogether."""
    if error.validator == "type":
        return not error.relative_path
    if error.validator in _ONE_OF_MANY:
        # A group of options, none of which was the aim.
        return not error.relative_path and not _aimed_options(error)
    one_value = error.validator == "const" or (
        error.validator == "enum" and len(error.validator_value) == 1
    )
    return one_value and len(error.relative_path) <= 1


def _useful_errors(error: ValidationError) -> list[ValidationError]:
    """
    The errors that say what is wrong. A value that fits none of several
    options reports the complaints of every option. Only the option the value
    was aiming at helps, so the others are left out.
    """
    if error.validator not in _ONE_OF_MANY:
        return [error]
    aimed_at = _aimed_options(error)
    if not aimed_at:
        return [error]
    closest = min(aimed_at, key=len)
    return [useful for sub in closest for useful in _useful_errors(sub)]


def _markers(error: ValidationError) -> set[str]:
    """The fixed markers that no option of the error accepts."""
    found: set[str] = set()
    for sub in error.context or []:
        if sub.validator in _ONE_OF_MANY and not sub.relative_path:
            found |= _markers(sub)
        elif sub.relative_path and _is_other_option(sub):
            found.add(str(sub.relative_path[0]))
    return found


def _place(error: ValidationError) -> str:
    return "/".join(str(part) for part in error.absolute_path) or "(root)"


def _reason(error: ValidationError) -> str:
    value = error.instance
    if error.validator in _SIZE_REASONS:
        text = _SIZE_REASONS[error.validator].format(
            size=len(value) if hasattr(value, "__len__") else "?",
            value=value,
            limit=error.validator_value,
        )
    elif error.validator in _ONE_OF_MANY:
        markers = sorted(_markers(error))
        text = "fits none of the allowed options"
        if markers:
            text += f" (check {', '.join(markers)} against the MENU)"
    else:
        text = error.message[:200]
    return f"{_place(error)}: {text}"


# An answer that overshoots a size limit is not wrong, only too much: a seventh
# column in a table of six, a chart taller than the tallest. It is cut back to
# the limit here, which costs nothing. Asking the model again costs a call.
_TRIMS = {
    "maxItems": lambda value, limit: value[:limit],
    "maxLength": lambda value, limit: value[:limit].rstrip(),
    "maximum": lambda _value, limit: limit,
    "minimum": lambda _value, limit: limit,
}


def _find_errors(validator: Draft202012Validator, answer: Any) -> list:
    return sorted(
        (
            useful
            for error in validator.iter_errors(answer)
            for useful in _useful_errors(error)
        ),
        key=lambda error: [str(part) for part in error.absolute_path],
    )


def _trim_to_limits(answer: Any, errors: list[ValidationError]) -> list[str]:
    """Cut values that overshoot a size limit back to it. Returns the places."""
    trimmed = []
    # Outer values first: cutting a list may remove an inner value's place.
    for error in sorted(errors, key=lambda error: len(error.absolute_path)):
        if error.validator not in _TRIMS or not error.absolute_path:
            continue
        *path, last = error.absolute_path
        try:
            parent = answer
            for part in path:
                parent = parent[part]
            parent[last] = _TRIMS[error.validator](parent[last], error.validator_value)
        except (KeyError, IndexError, TypeError):
            continue
        trimmed.append(f"{_place(error)} ({error.validator})")
    return trimmed


def validate_answer(answer: Any, envelope: dict[str, Any]) -> dict[str, Any]:
    """
    Return the answer if it matches the envelope; else raise with reasons.
    A value that only overshoots a size limit is cut back to it first.
    """
    # A copy: the answer is changed in place when it is cut back.
    answer = normalize_answer(copy.deepcopy(answer))
    # An explicit, empty registry: a reference is never fetched over the network.
    validator = Draft202012Validator(envelope, registry=Registry())
    errors = _find_errors(validator, answer)
    if errors:
        trimmed = _trim_to_limits(answer, errors)
        if trimmed:
            logger.info("generative_view: answer cut back at %s", ", ".join(trimmed))
            errors = _find_errors(validator, answer)
    if errors:
        shown = errors[:MAX_REASONS]
        places = [f"{_place(error)} ({error.validator})" for error in shown]
        raise AnswerInvalidError(
            [_reason(error) for error in shown], list(dict.fromkeys(places))
        )
    is_view = answer["outcome"] == Outcome.view.value
    if is_view and answer["recipe"] is None:
        raise AnswerInvalidError(
            ['recipe: required when the outcome is "view"'], ["recipe (required)"]
        )
    if not is_view:
        answer = {**answer, "recipe": None}
    return answer
