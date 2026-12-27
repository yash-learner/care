import json
from unittest.mock import Mock, patch

import requests
from django.test import SimpleTestCase

from care.generative_view import schema
from care.generative_view.providers import openai_compatible
from care.generative_view.providers.base import ComposeInput, ProviderError
from care.generative_view.providers.openai_compatible import OpenAICompatibleProvider
from care.generative_view.tests import helpers

POST = "care.generative_view.providers.openai_compatible.requests.post"
ANSWER = {
    "outcome": "view",
    "recipe": {
        "version": 1,
        "title": "Vitals",
        "rows": [
            {
                "columns": [
                    {"span": 12, "blocks": [{"kind": "widget", "type": "vitals"}]}
                ]
            }
        ],
    },
}


def reply(content=None, status=200, message=None):
    """A chat-completions response with one message."""
    response = Mock(status_code=status, text="provider said no")
    if message is None:
        message = {"role": "assistant", "content": content}
    response.json.return_value = {"choices": [{"message": message}]}
    return response


class OpenAICompatibleProviderTests(SimpleTestCase):
    def setUp(self):
        # What a provider accepted is remembered per process: start clean.
        openai_compatible._ACCEPTED_FORMAT.clear()  # noqa: SLF001
        self.data = ComposeInput(
            request="Show vitals",
            menu=helpers.menu(),
            previous=None,
            envelope=schema.build_envelope_schema(helpers.recipe_schema()),
        )

    def provider(self, response_format="auto"):
        return OpenAICompatibleProvider(
            api_key="test-key",
            api_base="https://llm.example.test/v1/",
            model="test-model",
            timeout=7,
            response_format=response_format,
        )

    def test_it_asks_for_strict_output_and_sends_no_patient_data(self):
        with patch(POST, return_value=reply(json.dumps(ANSWER))) as post:
            answer = self.provider().compose(self.data)

        self.assertEqual(answer, ANSWER)
        (url,), kwargs = post.call_args
        self.assertEqual(url, "https://llm.example.test/v1/chat/completions")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer test-key")
        self.assertEqual(kwargs["timeout"], 7)
        body = kwargs["json"]
        self.assertEqual(
            set(body), {"model", "messages", "response_format"}, "nothing else is sent"
        )
        self.assertEqual(body["model"], "test-model")
        response_format = body["response_format"]
        self.assertEqual(response_format["type"], "json_schema")
        self.assertTrue(response_format["json_schema"]["strict"] is True)
        self.assertEqual(
            response_format["json_schema"]["schema"],
            schema.to_strict_schema(self.data.envelope),
        )
        system, user = body["messages"]
        self.assertEqual(system["role"], "system")
        # The user message is exactly the request and the menu, as data.
        self.assertEqual(
            json.loads(user["content"]),
            {"request": "Show vitals", "menu": self.data.menu},
        )
        # The request comes before the long menu: a model follows it better.
        self.assertTrue(user["content"].startswith('{"request":"Show vitals","menu":'))

    def test_the_view_on_screen_goes_along_for_a_follow_up(self):
        data = ComposeInput(
            request="add allergies",
            menu=self.data.menu,
            previous=ANSWER["recipe"],
            envelope=self.data.envelope,
        )
        with patch(POST, return_value=reply(json.dumps(ANSWER))) as post:
            self.provider().compose(data)
        user = post.call_args.kwargs["json"]["messages"][1]
        self.assertEqual(
            json.loads(user["content"])["previous_recipe"], ANSWER["recipe"]
        )

    def test_the_limits_are_left_out_when_the_provider_rejects_them(self):
        responses = [reply(status=400), reply(json.dumps(ANSWER))]
        with patch(POST, side_effect=responses) as post:
            answer = self.provider().compose(self.data)

        self.assertEqual(answer, ANSWER)
        self.assertEqual(post.call_count, 2)
        second = post.call_args_list[1].kwargs["json"]["response_format"]
        self.assertEqual(second["type"], "json_schema")
        self.assertEqual(
            second["json_schema"]["schema"],
            schema.to_strict_schema(self.data.envelope, limits=False),
        )

    def test_auto_falls_back_to_json_mode_when_strict_is_rejected(self):
        responses = [reply(status=400), reply(status=400), reply(json.dumps(ANSWER))]
        with patch(POST, side_effect=responses) as post:
            answer = self.provider().compose(self.data)

        self.assertEqual(answer, ANSWER)
        self.assertEqual(post.call_count, 3)
        last = post.call_args_list[2].kwargs["json"]
        self.assertEqual(last["response_format"], {"type": "json_object"})
        # In JSON mode the schema travels in the prompt instead.
        self.assertIn("JSON Schema", last["messages"][0]["content"])
        first = post.call_args_list[0].kwargs["json"]
        self.assertNotIn("JSON Schema", first["messages"][0]["content"])

    def test_the_format_a_provider_took_is_remembered(self):
        responses = [reply(status=400), reply(status=400), reply(json.dumps(ANSWER))]
        with patch(POST, side_effect=responses):
            self.provider().compose(self.data)

        # The next request skips the two formats that were rejected.
        with patch(POST, return_value=reply(json.dumps(ANSWER))) as post:
            self.provider().compose(self.data)
        self.assertEqual(post.call_count, 1)
        self.assertEqual(
            post.call_args.kwargs["json"]["response_format"], {"type": "json_object"}
        )

    def test_a_failed_request_is_not_remembered_as_a_format(self):
        # Every format answers 400: something else is wrong (a bad model name).
        with (
            patch(POST, return_value=reply(status=400)),
            self.assertRaises(ProviderError),
        ):
            self.provider().compose(self.data)

        with patch(POST, return_value=reply(json.dumps(ANSWER))) as post:
            self.provider().compose(self.data)
        self.assertEqual(
            post.call_args.kwargs["json"]["response_format"]["type"], "json_schema"
        )

    def test_strict_only_never_falls_back_to_json_mode(self):
        with (
            patch(POST, return_value=reply(status=400)) as post,
            self.assertRaises(ProviderError) as caught,
        ):
            self.provider("json_schema").compose(self.data)
        # Strict with the limits, then strict without them. Never plain JSON.
        self.assertEqual(post.call_count, 2)
        for call in post.call_args_list:
            self.assertEqual(
                call.kwargs["json"]["response_format"]["type"], "json_schema"
            )
        self.assertEqual(caught.exception.status, 400)

    def test_json_mode_only_skips_strict(self):
        with patch(POST, return_value=reply(json.dumps(ANSWER))) as post:
            self.provider("json_object").compose(self.data)
        self.assertEqual(post.call_count, 1)
        self.assertEqual(
            post.call_args.kwargs["json"]["response_format"], {"type": "json_object"}
        )

    def test_token_counts_are_logged_and_nothing_else_of_the_answer(self):
        response = reply(json.dumps(ANSWER))
        response.json.return_value["usage"] = {
            "prompt_tokens": 9000,
            "completion_tokens": 120,
            "prompt_tokens_details": {"cached_tokens": 8800},
        }
        with (
            patch(POST, return_value=response),
            self.assertLogs(openai_compatible.logger, "INFO") as logs,
        ):
            self.provider().compose(self.data)
        self.assertEqual(
            [record.getMessage() for record in logs.records],
            ["generative_view: tokens in=9000 (reused=8800) out=120"],
        )

    def test_a_fenced_answer_is_read(self):
        fenced = f"```json\n{json.dumps(ANSWER)}\n```"
        with patch(POST, return_value=reply(fenced)):
            self.assertEqual(self.provider("json_object").compose(self.data), ANSWER)

    def test_a_refusal_is_an_unrelated_request(self):
        message = {"role": "assistant", "content": None, "refusal": "I can't do that"}
        with patch(POST, return_value=reply(message=message)):
            answer = self.provider().compose(self.data)
        self.assertEqual(answer, {"outcome": "unrelated", "recipe": None})

    def test_failures_become_provider_errors(self):
        cases = {
            "timeout": {"side_effect": requests.Timeout()},
            "no network": {"side_effect": requests.ConnectionError()},
            "server error": {"return_value": reply(status=500)},
            "wrong key": {"return_value": reply(status=401)},
            "not json": {"return_value": reply("Here is your view!")},
            "empty": {"return_value": reply("  ")},
            "no message": {"return_value": Mock(status_code=200, json=dict)},
        }
        for name, mock in cases.items():
            with (
                self.subTest(name),
                patch(POST, **mock),
                self.assertRaises(ProviderError),
            ):
                self.provider().compose(self.data)

    def test_a_failure_never_carries_the_key(self):
        with (
            patch(POST, side_effect=requests.ConnectionError("Bearer test-key")),
            self.assertRaises(ProviderError) as caught,
        ):
            self.provider().compose(self.data)
        self.assertNotIn("test-key", caught.exception.detail)

    def test_repair_shows_the_model_its_answer_and_the_reasons(self):
        bad = {"outcome": "view", "recipe": None}
        with patch(POST, return_value=reply(json.dumps(ANSWER))) as post:
            answer = self.provider().repair(self.data, bad, ["recipe: required"])

        self.assertEqual(answer, ANSWER)
        messages = post.call_args.kwargs["json"]["messages"]
        self.assertEqual(
            [item["role"] for item in messages],
            ["system", "user", "assistant", "user"],
        )
        self.assertEqual(json.loads(messages[2]["content"]), bad)
        self.assertIn("recipe: required", messages[3]["content"])
