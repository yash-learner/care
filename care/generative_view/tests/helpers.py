"""
The menu and recipe schema exactly as the frontend sends them, so the tests
work on the real contract. They are written from care_fe's catalog
(`menuFromCatalog` and `recipeJsonSchema`); write them again when it changes.
"""

import json
from functools import cache
from pathlib import Path
from typing import Any

FIXTURES = Path(__file__).parent / "fixtures"


@cache
def _load(name: str) -> str:
    return (FIXTURES / name).read_text()


def menu() -> dict[str, Any]:
    return json.loads(_load("menu.json"))


def recipe_schema() -> dict[str, Any]:
    return json.loads(_load("recipe_schema.json"))


def sample_recipes() -> dict[str, dict[str, Any]]:
    return json.loads(_load("sample_recipes.json"))


def blocks(recipe: dict[str, Any]) -> list[dict[str, Any]]:
    """The blocks of a recipe's columns, left to right, top to bottom."""
    return [
        block
        for row in recipe["rows"]
        for column in row["columns"]
        for block in column["blocks"]
    ]


def spans(recipe: dict[str, Any]) -> list[list[int]]:
    return [[column["span"] for column in row["columns"]] for row in recipe["rows"]]
