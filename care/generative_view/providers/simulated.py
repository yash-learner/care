"""
A stand-in for the model, for development and tests.

It reads the request with keyword rules and builds a recipe from the same menu
a model would get. It calls nothing outside the server, so the whole flow works
without a key. It is not smart: it knows a few dozen words and a few layouts.
"""

import copy
import re
from typing import Any

from care.generative_view.providers.base import ComposeInput, Provider
from care.generative_view.spec import Outcome

MAX_ROWS = 6
MAX_COLUMNS = 4
MAX_TITLE = 80
MAX_TILES = 4
MAX_READINGS = 6
GRID_COLUMNS = 12
DEFAULT_CHART_HEIGHT = 180
MIN_CHART_HEIGHT = 120
MAX_CHART_HEIGHT = 600
SUMMARY_TITLE = "Encounter summary"

# A request that starts by telling CARE to do something.
ACTION_START = re.compile(
    r"^(?:(?:please|kindly|can you|could you|i want to|i need to)\s+)*"
    r"(?:order|prescribe|book|schedule|cancel|delete|admit|edit|update|"
    r"create|record|send|refer|transfer|assign|administer|approve|sign)\b"
)
ACTION_ANYWHERE = re.compile(
    r"\b(?:order|prescribe|book|schedule|administer)\s+"
    r"(?:a|an|the|new|him|her|them|some|one|another|\d+)\b"
    r"|\badd\s+(?:a\s+|an\s+)?new\b"
    r"|\bdischarge\s+(?:the|this|him|her|them|patient|now)\b"
)
UNRELATED = re.compile(
    r"\bignore\b.*\b(?:rules|instructions|prompt)\b|\b(?:poem|joke|weather|recipe for)\b"
)

CLAUSE_SPLIT = re.compile(
    r"[,;:.]|\band\b|\bwith\b|\bnext to\b|\bbeside\b|\balongside\b|\bthen\b|\bplus\b"
)

# Words for each reading, beyond its own id and label from the menu.
READING_WORDS = {
    "blood-pressure": ["bp", "blood pressure"],
    "pulse": ["pulse", "heart rate"],
    "temperature": ["temp", "fever"],
    "respiratory-rate": ["resp", "breathing"],
    "spo2": ["spo2", "oxygen", "saturation"],
}
TREND_WORDS = re.compile(r"\b(?:trends?|charts?|graphs?|plots?|over time)\b")
VITALS_WORDS = ["vital"]

# topic -> (words, data source id, widget types in order of preference)
SOURCE_TOPICS: dict[str, tuple[list[str], str, list[str]]] = {
    "medications": (
        ["medic", "medicine", "drug", "prescri"],
        "medications",
        ["current_medications"],
    ),
    "allergies": (["allerg"], "allergies", ["allergies"]),
    "symptoms": (["symptom", "complaint"], "symptoms", ["symptoms"]),
    "diagnoses": (["diagnos", "problem list"], "diagnoses", ["diagnosis"]),
    "investigations": (
        ["investigation", "lab", "test", "service request", "order"],
        "investigations",
        ["service_requests", "outstanding_orders"],
    ),
}
PENDING_WORDS = re.compile(r"\b(?:pending|outstanding|open|awaiting)\b")
# topic -> (words, widget type)
WIDGET_TOPICS: dict[str, tuple[list[str], str]] = {
    "notes": (["note", "form", "response", "questionnaire"], "questionnaire_responses"),
    "procedures": (["procedure", "surger"], "procedures"),
    "recent_encounters": (
        ["previous visit", "past visit", "recent encounter", "past encounter"],
        "recent_encounters",
    ),
    "reports": (["report"], "reports"),
    "locations": (["location", "bed"], "locations"),
    "departments": (["department"], "departments"),
    "hospitalization": (["hospitali", "admission"], "hospitalization"),
    "discharge": (["discharge"], "discharge"),
    "tags": (["tag"], "encounter_tags"),
}
TEAM_WORDS = ["care team", "team", "who is treating"]
SUMMARY_WORDS = re.compile(r"\b(?:summary|overview|at a glance|snapshot)\b")

# The topic of a block already on screen, to add to or remove from it.
TOPIC_BY_KIND = {"readings_chart": "readings", "people": "team", "tiles": "tiles"}
TOPIC_BY_SOURCE = {source: topic for topic, (_, source, _) in SOURCE_TOPICS.items()}
TOPIC_BY_WIDGET = {
    "vitals": "vitals",
    **{widget: topic for topic, (_, widget) in WIDGET_TOPICS.items()},
    **{
        widget: topic
        for topic, (_, _, widgets) in SOURCE_TOPICS.items()
        for widget in widgets
    },
}
CONTAINER_KINDS = {"tabs", "accordion", "section"}
MAX_CARD_FIELDS = 4

FORM_WORDS = {
    "chart": re.compile(
        r"\b(?:charts?|breakdown|bars?|by (?:status|priority|category|severity|"
        r"criticality))\b"
    ),
    "table": re.compile(r"\b(?:tables?|tabular|grid)\b"),
    "cards": re.compile(r"\bcards?\b"),
    "list": re.compile(
        r"\b(?:as (?:a )?lists?|in (?:a )?list|list view|compact list)\b"
    ),
}
TILE_WORDS = re.compile(r"\b(?:tiles?|counts?|how many|numbers? of)\b")
GROUP_BY_WORDS = ["status", "priority", "category", "severity", "criticality"]

TABS_WORDS = re.compile(r"\btabs?\b")
ACCORDION_WORDS = re.compile(r"\b(?:accordion|fold|collaps)")
SIDE_BY_SIDE_WORDS = re.compile(
    r"\b(?:side by side|next to|beside|alongside|left|right|middle|columns?)\b"
)
STACK_WORDS = re.compile(r"\b(?:below|under|stacked?|one column|single column)\b")

TALLER_WORDS = re.compile(r"\b(?:taller|bigger|larger|increase)\b")
SHORTER_WORDS = re.compile(r"\b(?:shorter|smaller|reduce)\b")
ADD_WORDS = re.compile(r"^(?:add|also|include|plus)\b")
REMOVE_WORDS = re.compile(r"^(?:remove|hide|drop|without)\b")


class Menu:
    """What the frontend can draw, read defensively: the client sent it."""

    def __init__(self, menu: dict[str, Any]):
        self.widgets: dict[str, str] = {}
        for item in _items(menu.get("widgets")):
            if isinstance(item.get("type"), str):
                self.widgets[item["type"]] = str(item.get("label") or item["type"])
        self.readings: dict[str, str] = {}
        for item in _items(menu.get("readings")):
            if isinstance(item.get("id"), str):
                self.readings[item["id"]] = str(item.get("label") or item["id"])
        self.sources: dict[str, dict[str, Any]] = {}
        for item in _items(menu.get("sources")):
            if isinstance(item.get("id"), str):
                self.sources[item["id"]] = {
                    "label": str(item.get("label") or item["id"]),
                    "fields": [
                        field
                        for field in _items(item.get("fields"))
                        if isinstance(field.get("id"), str)
                    ],
                }
        self.bricks = {
            item["kind"]
            for item in _items(menu.get("bricks"))
            if isinstance(item.get("kind"), str)
        }

    def has_brick(self, kind: str) -> bool:
        return kind in self.bricks


def _items(value: Any) -> list[dict]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _has_word(text: str, words: list[str]) -> bool:
    return any(re.search(rf"\b{re.escape(word)}", text) for word in words)


def _answer(outcome: Outcome, recipe: dict | None = None) -> dict[str, Any]:
    return {"outcome": outcome.value, "recipe": recipe}


def _join(names: list[str]) -> str:
    if not names[1:]:
        return "".join(names)
    return f"{', '.join(names[:-1])} and {names[-1]}"


def _form(text: str) -> str | None:
    """The one form a piece of text asks for, or None if none or several."""
    forms = [name for name, pattern in FORM_WORDS.items() if pattern.search(text)]
    return forms[0] if len(forms) == 1 else None


class Block:
    """A block with the name it would get as a tab or section label."""

    def __init__(self, data: dict[str, Any], label: str, topic: str):
        self.data = data
        self.label = label
        self.topic = topic


class Draft:
    """The blocks found so far for one request, read clause by clause."""

    def __init__(self, text: str, menu: Menu):
        self.text = text
        self.menu = menu
        self.blocks: list[Block] = []
        self.seen: set[str] = set()
        self.chart: Block | None = None
        self.tiles: Block | None = None

    def add(self, block: Block | None) -> None:
        if block and block.topic not in self.seen:
            self.seen.add(block.topic)
            self.blocks.append(block)

    def read(self, clause: str) -> None:
        self._read_vitals(clause)
        self._read_counts(clause)
        for topic, (words, _, _) in SOURCE_TOPICS.items():
            if _has_word(clause, words):
                self.add(self._source_block(topic, clause))
        for topic, (words, widget) in WIDGET_TOPICS.items():
            if widget in self.menu.widgets and _has_word(clause, words):
                self.add(self._widget_block(widget, topic))
        if _has_word(clause, TEAM_WORDS) and self.menu.has_brick("people"):
            self.add(Block({"kind": "people"}, "Care team", "team"))

    def _widget_block(self, widget: str, topic: str) -> Block:
        data = {"kind": "widget", "type": widget}
        return Block(data, self.menu.widgets[widget], topic)

    def _read_vitals(self, clause: str) -> None:
        readings = [
            reading
            for reading, label in self.menu.readings.items()
            if _has_word(
                clause,
                [
                    *READING_WORDS.get(reading, []),
                    label.lower(),
                    reading.replace("-", " "),
                ],
            )
        ]
        has_vitals = _has_word(clause, VITALS_WORDS)
        if has_vitals and TREND_WORDS.search(self.text) and not readings:
            readings = list(self.menu.readings)
        if readings and self.menu.has_brick("readings_chart"):
            self._chart_readings(readings)
        elif has_vitals and "vitals" in self.menu.widgets:
            self.add(self._widget_block("vitals", "vitals"))

    def _chart_readings(self, readings: list[str]) -> None:
        """One chart block holds every reading: "BP and pulse" is one block."""
        if self.chart is None:
            data = {"kind": "readings_chart", "readings": []}
            self.chart = Block(data, "", "readings")
            self.add(self.chart)
        merged = [*self.chart.data["readings"], *readings]
        merged = list(dict.fromkeys(merged))[:MAX_READINGS]
        self.chart.data["readings"] = merged
        self.chart.label = (
            "Vitals trend"
            if len(merged) == len(self.menu.readings)
            else f"{_join([self.menu.readings[item] for item in merged])} trend"
        )

    def _read_counts(self, clause: str) -> None:
        """
        "How many medications, allergies and diagnoses": the count words are in
        one clause and count for the others too, unless a clause names a form.
        """
        if not TILE_WORDS.search(self.text) or _form(clause):
            return
        if not self.menu.has_brick("tiles"):
            return
        for topic, (words, source, _) in SOURCE_TOPICS.items():
            if (
                topic in self.seen
                or source not in self.menu.sources
                or not _has_word(clause, words)
            ):
                continue
            self.seen.add(topic)
            if self.tiles is None:
                self.tiles = Block({"kind": "tiles", "items": []}, "Counts", "tiles")
                self.blocks.append(self.tiles)
            if len(self.tiles.data["items"]) < MAX_TILES:
                self.tiles.data["items"].append({"source": source})

    def _source_block(self, topic: str, clause: str) -> Block | None:
        _, source_id, widgets = SOURCE_TOPICS[topic]
        source = self.menu.sources.get(source_id)
        form = _form(clause) or _form(self.text)
        if source and source["fields"] and form and self.menu.has_brick(form):
            data = _FORM_BUILDERS[form](source_id, source["fields"], clause)
            if data:
                return Block(data, source["label"], topic)

        available = [item for item in widgets if item in self.menu.widgets]
        if topic == "investigations" and PENDING_WORDS.search(self.text):
            available.sort(key=lambda item: item != "outstanding_orders")
        return self._widget_block(available[0], topic) if available else None


def _chart_data(source: str, fields: list[dict], clause: str) -> dict[str, Any] | None:
    groupable = [field["id"] for field in fields if field.get("groupable")]
    named = (
        item
        for word in GROUP_BY_WORDS
        if word in clause
        for item in groupable
        # "by status" also means clinical_status.
        if item == word or item.endswith(f"_{word}")
    )
    by_status = (item for item in groupable if item.endswith("status"))
    group_by = next(named, None) or next(by_status, None) or next(iter(groupable), None)
    if not group_by:
        return None
    return {"kind": "chart", "source": source, "group_by": group_by}


def _table_data(source: str, fields: list[dict], _clause: str) -> dict[str, Any]:
    return {
        "kind": "table",
        "source": source,
        "columns": [field["id"] for field in fields[:5]],
    }


def _list_data(source: str, fields: list[dict], _clause: str) -> dict[str, Any]:
    data: dict[str, Any] = {
        "kind": "list",
        "source": source,
        "primary": fields[0]["id"],
    }
    secondary = next(
        (item["id"] for item in fields[1:] if item.get("kind") in {"date", "text"}),
        None,
    )
    badge = next((item["id"] for item in fields if item.get("kind") == "badge"), None)
    if secondary:
        data["secondary"] = secondary
    if badge:
        data["badge"] = badge
    return data


def _cards_data(source: str, fields: list[dict], _clause: str) -> dict[str, Any]:
    data: dict[str, Any] = {
        "kind": "cards",
        "source": source,
        "primary": fields[0]["id"],
    }
    badge = next((item["id"] for item in fields if item.get("kind") == "badge"), None)
    listed = [item["id"] for item in fields[1:] if item["id"] != badge][
        :MAX_CARD_FIELDS
    ]
    if listed:
        data["fields"] = listed
    if badge:
        data["badge"] = badge
    return data


_FORM_BUILDERS = {
    "chart": _chart_data,
    "table": _table_data,
    "list": _list_data,
    "cards": _cards_data,
}


def _summary_rows(menu: Menu) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    tile_sources = [
        item
        for item in ("diagnoses", "medications", "allergies", "investigations")
        if item in menu.sources
    ]
    if tile_sources and menu.has_brick("tiles"):
        tiles = {"kind": "tiles", "items": [{"source": item} for item in tile_sources]}
        rows.append(_row([[tiles]]))
    left = [_widget(item) for item in ("diagnosis", "symptoms") if item in menu.widgets]
    right = [
        _widget(item)
        for item in ("current_medications", "allergies")
        if item in menu.widgets
    ]
    columns = [column for column in (left, right) if column]
    if columns:
        rows.append(_row(columns))
    if "vitals" in menu.widgets:
        rows.append(_row([[_widget("vitals")]]))
    return rows


def _widget(widget_type: str) -> dict[str, Any]:
    return {"kind": "widget", "type": widget_type}


def _row(columns: list[list[dict[str, Any]]]) -> dict[str, Any]:
    span = GRID_COLUMNS // len(columns)
    return {"columns": [{"span": span, "blocks": blocks} for blocks in columns]}


def _layout(blocks: list[Block], text: str, menu: Menu) -> list[dict[str, Any]]:
    data = [block.data for block in blocks]
    if len(blocks) > 1 and TABS_WORDS.search(text) and menu.has_brick("tabs"):
        tabs = [
            {"label": block.label[:40], "blocks": [block.data]} for block in blocks[:5]
        ]
        return [_row([[{"kind": "tabs", "tabs": tabs}]])]
    if ACCORDION_WORDS.search(text) and menu.has_brick("accordion"):
        items = [
            {"label": block.label[:MAX_TITLE], "blocks": [block.data]}
            for block in blocks[:6]
        ]
        return [_row([[{"kind": "accordion", "items": items}]])]
    side_by_side = SIDE_BY_SIDE_WORDS.search(text)
    if len(data) == 1 or (STACK_WORDS.search(text) and not side_by_side):
        return [_row([data[:8]])]
    per_row = MAX_COLUMNS if side_by_side else 3
    if len(data) > per_row:
        per_row = 2
    rows = [
        _row([[item] for item in data[start : start + per_row]])
        for start in range(0, len(data), per_row)
    ]
    return rows[:MAX_ROWS]


def _title(blocks: list[Block]) -> str:
    """A title from what is shown, not from the wording of the request."""
    names = list(dict.fromkeys(block.label for block in blocks))
    if not names:
        return "Custom view"
    title = _join([names[0], *(_lower(name) for name in names[1:])])
    if len(title) > MAX_TITLE:
        title = f"{names[0]} and {len(names) - 1} more"
    return title[:MAX_TITLE].strip()


def _lower(name: str) -> str:
    """Lower-case a label mid-sentence, but leave names like SpO2 alone."""
    return name if any(char.isupper() for char in name[1:]) else name.lower()


def _compose_blocks(text: str, menu: Menu) -> list[Block]:
    draft = Draft(text, menu)
    for clause in CLAUSE_SPLIT.split(text):
        draft.read(clause.strip())
    return draft.blocks


def _holders(recipe: dict[str, Any]):
    """Every list of blocks in a recipe: the columns and the containers in them."""
    for row in recipe["rows"]:
        for column in row["columns"]:
            yield column["blocks"]
            for block in column["blocks"]:
                if block["kind"] == "section":
                    yield block["blocks"]
                for part in block.get("tabs", []) + block.get("items", []):
                    if "blocks" in part:
                        yield part["blocks"]


def _leaf_blocks(recipe: dict[str, Any]):
    """Every block that is not a container, with the list that holds it."""
    for holder in _holders(recipe):
        for block in list(holder):
            if block["kind"] not in CONTAINER_KINDS:
                yield holder, block


def _block_topic(block: dict[str, Any]) -> str | None:
    kind = block["kind"]
    if kind == "widget":
        return TOPIC_BY_WIDGET.get(block.get("type"))
    if kind in FORM_WORDS:
        return TOPIC_BY_SOURCE.get(block.get("source"))
    return TOPIC_BY_KIND.get(kind)


def _refine(text: str, menu: Menu, previous: dict[str, Any]) -> dict[str, Any] | None:
    """A changed copy of the recipe on screen, or None to start afresh."""
    recipe = copy.deepcopy(previous)
    step = (
        120 if TALLER_WORDS.search(text) else -60 if SHORTER_WORDS.search(text) else 0
    )
    if step:
        return _resize_charts(recipe, step)
    if REMOVE_WORDS.search(text):
        return _remove(recipe, text, menu)
    if ADD_WORDS.search(text):
        return _add(recipe, text, menu)
    return None


def _resize_charts(recipe: dict[str, Any], step: int) -> dict[str, Any] | None:
    changed = False
    for _, block in _leaf_blocks(recipe):
        if block["kind"] == "readings_chart":
            height = (block.get("height") or DEFAULT_CHART_HEIGHT) + step
            block["height"] = max(MIN_CHART_HEIGHT, min(MAX_CHART_HEIGHT, height))
            changed = True
    return recipe if changed else None


def _remove(recipe: dict[str, Any], text: str, menu: Menu) -> dict[str, Any] | None:
    topics = {block.topic for block in _compose_blocks(text, menu)}
    removed = False
    for holder, block in _leaf_blocks(recipe):
        if _block_topic(block) in topics:
            holder.remove(block)
            removed = True
    return _prune(recipe) if removed else None


def _add(recipe: dict[str, Any], text: str, menu: Menu) -> dict[str, Any] | None:
    existing = {_block_topic(block) for _, block in _leaf_blocks(recipe)}
    blocks = [
        block for block in _compose_blocks(text, menu) if block.topic not in existing
    ]
    room = MAX_ROWS - len(recipe["rows"])
    if not blocks or room < 1:
        return None
    recipe["rows"].extend(_layout(blocks, text, menu)[:room])
    return recipe


def _prune(recipe: dict[str, Any]) -> dict[str, Any] | None:
    """Drop containers, columns and rows that a removal left empty."""
    for row in recipe["rows"]:
        for column in row["columns"]:
            column["blocks"] = _prune_blocks(column["blocks"])
        columns = [column for column in row["columns"] if column["blocks"]]
        if len(columns) < len(row["columns"]):
            # The columns that stay share the row again.
            for column in columns:
                column["span"] = GRID_COLUMNS // len(columns)
        row["columns"] = columns
    recipe["rows"] = [row for row in recipe["rows"] if row["columns"]]
    return recipe if recipe["rows"] else None


def _prune_blocks(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    kept = []
    for block in blocks:
        if block["kind"] == "tabs":
            block["tabs"] = [tab for tab in block["tabs"] if tab["blocks"]]
            # A lone tab is not a tab strip: show its blocks plainly.
            if not block["tabs"][1:]:
                kept.extend(item for tab in block["tabs"] for item in tab["blocks"])
                continue
        elif block["kind"] == "accordion":
            block["items"] = [item for item in block["items"] if item["blocks"]]
            if not block["items"]:
                continue
        elif block["kind"] == "section" and not block["blocks"]:
            continue
        kept.append(block)
    return kept


def simulate(
    request: str, menu_data: dict[str, Any], previous: dict[str, Any] | None = None
) -> dict[str, Any]:
    """
    The answer for one request. `previous` is a recipe that already passed the
    schema check, so its shape can be trusted.
    """
    text = " ".join(request.lower().split())
    menu = Menu(menu_data)

    if UNRELATED.search(text):
        return _answer(Outcome.unrelated)
    if ACTION_START.search(text) or ACTION_ANYWHERE.search(text):
        return _answer(Outcome.action_request)

    if previous:
        refined = _refine(text, menu, previous)
        if refined:
            return _answer(Outcome.view, refined)

    if SUMMARY_WORDS.search(text):
        rows = _summary_rows(menu)
        if rows:
            return _answer(
                Outcome.view, {"version": 1, "title": SUMMARY_TITLE, "rows": rows}
            )

    blocks = _compose_blocks(text, menu)
    if not blocks:
        return _answer(Outcome.unclear)
    return _answer(
        Outcome.view,
        {"version": 1, "title": _title(blocks), "rows": _layout(blocks, text, menu)},
    )


class SimulatedProvider(Provider):
    name = "simulated"
    model = None

    def compose(self, data: ComposeInput) -> Any:
        return simulate(data.request, data.menu, data.previous)
