from django.test import SimpleTestCase
from jsonschema import Draft202012Validator

from care.generative_view import schema
from care.generative_view.tests import helpers

VIEW = "view"


def view(recipe):
    return {"outcome": VIEW, "recipe": recipe}


def recipe(*blocks, span=12):
    return {
        "version": 1,
        "title": "A view",
        "rows": [{"columns": [{"span": span, "blocks": list(blocks)}]}],
    }


class EnvelopeSchemaTests(SimpleTestCase):
    def setUp(self):
        self.envelope = schema.build_envelope_schema(helpers.recipe_schema())

    def assert_rejected(self, answer):
        with self.assertRaises(schema.AnswerInvalidError) as caught:
            schema.validate_answer(answer, self.envelope)
        return caught.exception

    def test_the_sample_recipes_of_the_frontend_are_valid(self):
        for name, sample in helpers.sample_recipes().items():
            with self.subTest(name):
                checked = schema.validate_answer(view(sample), self.envelope)
                self.assertEqual(checked["recipe"], sample)

    def test_a_view_needs_a_recipe(self):
        error = self.assert_rejected({"outcome": VIEW, "recipe": None})
        self.assertIn("required", str(error))

    def test_other_outcomes_never_carry_a_recipe(self):
        answer = {"outcome": "action_request", "recipe": recipe({"kind": "divider"})}
        checked = schema.validate_answer(answer, self.envelope)
        self.assertIsNone(checked["recipe"])

    def test_an_unknown_outcome_is_rejected(self):
        self.assert_rejected({"outcome": "done", "recipe": None})

    def test_an_answer_that_is_not_an_object_is_rejected(self):
        for answer in ("view", None, [], 3):
            with self.subTest(answer=answer):
                self.assert_rejected(answer)

    def test_a_widget_the_menu_does_not_list_is_rejected(self):
        self.assert_rejected(view(recipe({"kind": "widget", "type": "quick_actions"})))

    def test_a_block_kind_the_contract_does_not_know_is_rejected(self):
        self.assert_rejected(view(recipe({"kind": "html", "html": "<b>hi</b>"})))

    def test_extra_keys_are_rejected(self):
        block = {"kind": "caption", "text": "Notes", "href": "https://example.com"}
        self.assert_rejected(view(recipe(block)))

    def test_a_field_that_is_not_of_the_source_is_rejected(self):
        block = {"kind": "table", "source": "allergies", "columns": ["dosage"]}
        self.assert_rejected(view(recipe(block)))

    def test_an_answer_over_a_size_limit_is_cut_back_not_refused(self):
        # What a real model sent: every field of the source, one more than fits.
        columns = [
            "name",
            "dosage",
            "status",
            "priority",
            "prescribed_on",
            "prescribed_by",
            "note",
        ]
        answer = view(
            recipe(
                {"kind": "table", "source": "medications", "columns": columns},
                {"kind": "caption", "text": "x" * 201},
                {"kind": "readings_chart", "readings": ["pulse"], "height": 5000},
                {"kind": "readings_chart", "readings": ["pulse"], "height": 5},
                span=13,
            )
        )
        before = str(answer)
        with self.assertLogs(schema.logger, "INFO") as logs:
            checked = schema.validate_answer(answer, self.envelope)
        table, caption, tall, short = helpers.blocks(checked["recipe"])
        self.assertEqual(table["columns"], columns[:6])
        self.assertEqual(caption["text"], "x" * 200)
        self.assertEqual((tall["height"], short["height"]), (600, 120))
        self.assertEqual(helpers.spans(checked["recipe"]), [[12]])
        self.assertEqual(str(answer), before, "the provider's answer is not changed")
        # The log names the places and the rules, never the text.
        message = logs.records[0].getMessage()
        self.assertIn("blocks/0/columns (maxItems)", message)
        self.assertNotIn("xxx", message)

    def test_too_many_blocks_are_cut_back_with_what_is_inside_them(self):
        blocks = [{"kind": "caption", "text": "y" * 300} for _ in range(9)]
        checked = schema.validate_answer(view(recipe(*blocks)), self.envelope)
        kept = helpers.blocks(checked["recipe"])
        self.assertEqual(len(kept), 8)
        self.assertEqual({len(block["text"]) for block in kept}, {200})

    def test_what_cutting_back_cannot_mend_is_still_refused(self):
        too_few = {"kind": "tiles", "items": []}
        error = self.assert_rejected(view(recipe(too_few)))
        self.assertEqual(
            error.errors,
            [
                "recipe/rows/0/columns/0/blocks/0/items: "
                "too few items (0), at least 1 needed"
            ],
        )

    def test_nulls_from_strict_output_count_as_absent(self):
        block = {
            "kind": "readings_chart",
            "readings": ["pulse"],
            "title": None,
            "height": None,
            "columns": None,
        }
        checked = schema.validate_answer(view(recipe(block)), self.envelope)
        self.assertEqual(
            helpers.blocks(checked["recipe"]),
            [{"kind": "readings_chart", "readings": ["pulse"]}],
        )

    def test_errors_name_the_place(self):
        error = self.assert_rejected(view(recipe({"kind": "caption"})))
        self.assertTrue(error.errors)
        self.assertTrue(error.errors[0].startswith("recipe"))

    def test_only_the_option_that_was_meant_complains(self):
        # Not the fields of every other source, which would bury the reason.
        block = {"kind": "table", "source": "allergies", "columns": ["dosage"]}
        error = self.assert_rejected(view(recipe(block)))
        self.assertEqual(len(error.errors), 1)
        self.assertIn("'dosage' is not one of", error.errors[0])
        self.assertIn("criticality", error.errors[0])

    def test_a_block_inside_tabs_is_explained_too(self):
        chart = {"kind": "readings_chart", "readings": ["made-up"]}
        tabs = {
            "kind": "tabs",
            "tabs": [
                {"label": "Trends", "blocks": [chart]},
                {"label": "Allergies", "blocks": [{"kind": "divider"}]},
            ],
        }
        error = self.assert_rejected(view(recipe(tabs)))
        self.assertEqual(len(error.errors), 1)
        self.assertTrue(
            error.errors[0].startswith(
                "recipe/rows/0/columns/0/blocks/0/tabs/0/blocks/0/readings/0: "
                "'made-up' is not one of"
            ),
            error.errors,
        )

    def test_a_kind_that_does_not_exist_says_what_to_check(self):
        error = self.assert_rejected(view(recipe({"kind": "pie", "source": "x"})))
        self.assertEqual(len(error.errors), 1)
        self.assertIn("fits none of the allowed options", error.errors[0])
        self.assertIn("kind", error.errors[0])

    def test_places_for_the_log_carry_no_text_of_the_answer(self):
        block = {"kind": "table", "source": "allergies", "columns": ["Name Surname"]}
        error = self.assert_rejected(view(recipe(block)))
        self.assertEqual(
            error.places, ["recipe/rows/0/columns/0/blocks/0/columns/0 (enum)"]
        )
        # The reasons are for the model, which wrote the text itself.
        self.assertIn("Name Surname", error.errors[0])


class RecipeSchemaSafetyTests(SimpleTestCase):
    def test_the_schema_must_describe_an_object(self):
        for bad in ({}, {"type": "array"}, {"type": "string"}):
            with self.subTest(bad=bad), self.assertRaises(schema.RecipeSchemaError):
                schema.build_envelope_schema(bad)

    def test_a_reference_outside_the_document_is_refused(self):
        for ref in ("https://example.com/schema.json", "file:///etc/passwd", "other"):
            bad = {"type": "object", "properties": {"title": {"$ref": ref}}}
            with self.subTest(ref=ref), self.assertRaises(schema.RecipeSchemaError):
                schema.build_envelope_schema(bad)

    def test_ids_and_anchors_are_refused(self):
        for key in ("$id", "$anchor", "$dynamicAnchor"):
            bad = {"type": "object", key: "https://example.com/a"}
            with self.subTest(key=key), self.assertRaises(schema.RecipeSchemaError):
                schema.build_envelope_schema(bad)

    def test_a_schema_that_is_not_json_schema_is_refused(self):
        bad = {"type": "object", "properties": {"title": {"type": "letters"}}}
        with self.assertRaises(schema.RecipeSchemaError):
            schema.build_envelope_schema(bad)

    def test_a_very_deep_schema_is_refused(self):
        deep: dict = {"type": "string"}
        for _ in range(schema.MAX_SCHEMA_DEPTH + 2):
            deep = {"type": "array", "items": deep}
        with self.assertRaises(schema.RecipeSchemaError):
            schema.build_envelope_schema({"type": "object", "properties": {"a": deep}})

    def test_client_patterns_never_run_on_the_server(self):
        # A slow regular expression from a client must not reach the validator.
        risky = {
            "type": "object",
            "properties": {"title": {"type": "string", "pattern": "^(a+)+$"}},
        }
        envelope = schema.build_envelope_schema(risky)
        self.assertNotIn("pattern", str(envelope))
        answer = {"outcome": VIEW, "recipe": {"title": "a" * 40 + "!"}}
        self.assertEqual(schema.validate_answer(answer, envelope), answer)

    def test_a_property_named_like_a_keyword_is_kept(self):
        tricky = {
            "type": "object",
            "properties": {
                "pattern": {"type": "string"},
                "$id": {"type": "string"},
                "items": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["pattern"],
            "additionalProperties": False,
        }
        envelope = schema.build_envelope_schema(tricky)
        answer = {"outcome": VIEW, "recipe": {"pattern": "x", "items": ["y"]}}
        self.assertEqual(schema.validate_answer(answer, envelope), answer)


class StrictSchemaTests(SimpleTestCase):
    def setUp(self):
        self.envelope = schema.build_envelope_schema(helpers.recipe_schema())
        self.strict = schema.to_strict_schema(self.envelope)

    def schemas(self, node):
        """Every schema object in a schema, the root included."""
        if not isinstance(node, dict):
            return
        yield node
        for key, value in node.items():
            if key in {"properties", "$defs"}:
                for item in value.values():
                    yield from self.schemas(item)
            elif key == "items":
                yield from self.schemas(value)
            elif key == "anyOf":
                for item in value:
                    yield from self.schemas(item)

    def test_it_is_still_a_valid_schema(self):
        Draft202012Validator.check_schema(self.strict)

    def test_only_strict_keywords_and_size_limits_remain(self):
        allowed = schema.STRICT_KEYWORDS | schema.LIMIT_KEYWORDS
        for node in self.schemas(self.strict):
            self.assertLessEqual(set(node), allowed, node)

    def table_columns(self, strict):
        return next(
            node["properties"]["columns"]
            for node in self.schemas(strict)
            if node.get("properties", {}).get("kind", {}).get("enum") == ["table"]
        )

    def test_size_limits_go_to_the_provider(self):
        # A provider that enforces them cannot answer with a seventh column.
        columns = self.table_columns(self.strict)
        self.assertEqual((columns["minItems"], columns["maxItems"]), (1, 6))

    def test_without_limits_they_are_put_in_words(self):
        strict = schema.to_strict_schema(self.envelope, limits=False)
        Draft202012Validator.check_schema(strict)
        for node in self.schemas(strict):
            self.assertLessEqual(set(node), schema.STRICT_KEYWORDS, node)
        self.assertEqual(
            self.table_columns(strict)["description"], "Limits: 1 to 6 items."
        )

    def test_every_object_is_closed_and_lists_all_its_properties(self):
        objects = [
            node for node in self.schemas(self.strict) if node.get("type") == "object"
        ]
        self.assertGreater(len(objects), 10)
        for node in objects:
            self.assertTrue(node["additionalProperties"] is False)
            self.assertEqual(sorted(node["required"]), sorted(node["properties"]))

    def test_an_optional_property_may_be_null(self):
        chart = next(
            node
            for node in self.schemas(self.strict)
            if node.get("properties", {}).get("kind", {}).get("enum")
            == ["readings_chart"]
        )
        height = chart["properties"]["height"]
        self.assertIn({"type": "null"}, height["anyOf"])
        self.assertNotIn("anyOf", chart["properties"]["readings"])

    def test_a_strict_answer_passes_the_real_check(self):
        # What a model returns under the strict schema: every key, null if unused.
        strict_blocks = [
            {"kind": "widget", "type": "vitals", "title": None},
            {
                "kind": "widget",
                "type": "questionnaire_responses",
                "title": "Latest notes",
                "config": {
                    "only_unstructured": True,
                    "authored_by": None,
                    "limit": None,
                },
            },
            {
                "kind": "list",
                "source": "allergies",
                "primary": "name",
                "secondary": None,
                "badge": "criticality",
                "limit": None,
                "title": None,
            },
        ]
        answer = {"outcome": VIEW, "recipe": recipe(*strict_blocks)}
        Draft202012Validator(self.strict).validate(answer)
        checked = schema.validate_answer(answer, self.envelope)
        self.assertEqual(
            helpers.blocks(checked["recipe"]),
            [
                {"kind": "widget", "type": "vitals"},
                {
                    "kind": "widget",
                    "type": "questionnaire_responses",
                    "title": "Latest notes",
                    "config": {"only_unstructured": True},
                },
                {
                    "kind": "list",
                    "source": "allergies",
                    "primary": "name",
                    "badge": "criticality",
                },
            ],
        )

    def test_a_schema_strict_output_cannot_express_is_reported(self):
        envelope = schema.build_envelope_schema(
            {"type": "object", "allOf": [{"required": ["a"]}]}
        )
        with self.assertRaises(schema.StrictSchemaUnsupportedError):
            schema.to_strict_schema(envelope)

    def test_one_of_becomes_any_of(self):
        envelope = schema.build_envelope_schema(
            {
                "type": "object",
                "properties": {
                    "a": {"oneOf": [{"type": "string"}, {"type": "number"}]}
                },
                "required": ["a"],
            }
        )
        strict = schema.to_strict_schema(envelope)
        self.assertNotIn("oneOf", str(strict))
        Draft202012Validator.check_schema(strict)
