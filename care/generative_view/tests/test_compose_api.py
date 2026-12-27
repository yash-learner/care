from unittest.mock import patch

from django.test import override_settings
from django.urls import reverse
from rest_framework import status

from care.generative_view.providers.base import Provider, ProviderError
from care.generative_view.tests import helpers
from care.utils.tests.base import CareAPITestBase

GET_PROVIDER = "care.generative_view.composer.get_provider"
VIEW = {
    "version": 1,
    "title": "Vitals",
    "rows": [
        {"columns": [{"span": 12, "blocks": [{"kind": "widget", "type": "vitals"}]}]}
    ],
}


class ScriptedProvider(Provider):
    """Answers with what the test hands it, one answer per call."""

    name = "scripted"
    model = "scripted-1"

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def _next(self, call):
        self.calls.append(call)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def compose(self, data):
        return self._next(("compose", data))

    def repair(self, data, answer, errors):
        return self._next(("repair", answer, errors))


@override_settings(
    GENERATIVE_VIEW_ENABLED=True,
    GENERATIVE_VIEW_PROVIDER="simulated",
    GENERATIVE_VIEW_API_KEY="",
)
class ComposeViewAPITests(CareAPITestBase):
    def setUp(self):
        super().setUp()
        self.user = self.create_user()
        self.client.force_authenticate(user=self.user)
        self.url = reverse("generative-view-compose")

    def body(self, request="Show vitals", **extra):
        return {
            "request": request,
            "menu": helpers.menu(),
            "recipe_schema": helpers.recipe_schema(),
            **extra,
        }

    def post(self, body):
        return self.client.post(self.url, body, format="json")

    def scripted(self, *answers):
        provider = ScriptedProvider(*answers)
        return provider, patch(GET_PROVIDER, return_value=provider)

    # Who may call it

    def test_it_needs_a_signed_in_user(self):
        self.client.force_authenticate(user=None)
        response = self.post(self.body())
        self.assertIn(
            response.status_code,
            {status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN},
        )

    @override_settings(GENERATIVE_VIEW_ENABLED=False)
    def test_it_is_off_unless_enabled(self):
        self.assertEqual(self.post(self.body()).status_code, status.HTTP_404_NOT_FOUND)

    def test_only_post_is_allowed(self):
        self.assertEqual(
            self.client.get(self.url).status_code, status.HTTP_405_METHOD_NOT_ALLOWED
        )

    @override_settings(DISABLE_RATELIMIT=False, GENERATIVE_VIEW_RATE_LIMIT="2/h")
    def test_each_user_has_their_own_limit(self):
        for _ in range(2):
            self.assertEqual(self.post(self.body()).status_code, status.HTTP_200_OK)
        self.assertEqual(
            self.post(self.body()).status_code, status.HTTP_429_TOO_MANY_REQUESTS
        )
        self.client.force_authenticate(user=self.create_user())
        self.assertEqual(self.post(self.body()).status_code, status.HTTP_200_OK)

    # The simulated flow, end to end

    def test_a_view_comes_back_with_who_made_it(self):
        response = self.post(self.body("BP and pulse trends next to current medicines"))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        data = response.json()
        self.assertEqual(set(data), {"outcome", "recipe", "provider", "model"})
        self.assertEqual(data["outcome"], "view")
        self.assertEqual(data["provider"], "simulated")
        self.assertIsNone(data["model"])
        self.assertEqual(helpers.spans(data["recipe"]), [[6, 6]])

    def test_an_action_request_gets_no_recipe(self):
        data = self.post(self.body("Order a CT scan")).json()
        self.assertEqual(data["outcome"], "action_request")
        self.assertIsNone(data["recipe"])

    def test_a_follow_up_changes_the_view_on_screen(self):
        data = self.post(self.body("add allergies", previous=VIEW)).json()
        self.assertEqual(data["outcome"], "view")
        self.assertEqual(
            helpers.blocks(data["recipe"]),
            [
                {"kind": "widget", "type": "vitals"},
                {"kind": "widget", "type": "allergies"},
            ],
        )

    def test_a_previous_recipe_that_breaks_the_contract_is_left_out(self):
        broken = {**VIEW, "rows": [{"columns": [{"span": 12, "blocks": "<script>"}]}]}
        provider, patched = self.scripted({"outcome": "unclear", "recipe": None})
        with patched:
            response = self.post(self.body("add allergies", previous=broken))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        ((_, data),) = provider.calls
        self.assertIsNone(data.previous)

    # What is checked before any provider is called

    def test_the_body_is_validated(self):
        cases = {
            "no request": self.body(request="   "),
            "long request": self.body(request="x" * 501),
            "menu is not an object": self.body(menu=[]),
            "no schema": {"request": "Show vitals", "menu": {}},
            "an unknown key": self.body(patient="8c7a"),
            "a huge menu": self.body(menu={"pad": "x" * 70_000}),
            "a huge previous recipe": self.body(previous={"pad": "x" * 40_000}),
        }
        provider, patched = self.scripted()
        with patched:
            for name, body in cases.items():
                with self.subTest(name):
                    response = self.post(body)
                    self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                    self.assertIn("errors", response.json())
        self.assertEqual(provider.calls, [])

    def test_a_schema_that_reaches_outside_is_refused(self):
        bad = {
            "type": "object",
            "properties": {"title": {"$ref": "https://example.com/x.json"}},
        }
        provider, patched = self.scripted()
        with patched:
            response = self.post(self.body(recipe_schema=bad))
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(provider.calls, [])

    def test_the_request_text_is_tidied_before_use(self):
        provider, patched = self.scripted({"outcome": "unclear", "recipe": None})
        with patched:
            self.post(self.body("  Show \n\n vitals\t"))
        ((_, data),) = provider.calls
        self.assertEqual(data.request, "Show vitals")

    # What a model's answer goes through

    def test_a_good_answer_is_passed_on(self):
        _, patched = self.scripted({"outcome": "view", "recipe": VIEW})
        with patched:
            data = self.post(self.body()).json()
        self.assertEqual(
            data,
            {
                "outcome": "view",
                "recipe": VIEW,
                "provider": "scripted",
                "model": "scripted-1",
            },
        )

    def test_a_bad_answer_gets_one_chance_to_be_corrected(self):
        bad = {
            "outcome": "view",
            "recipe": {
                **VIEW,
                "rows": [
                    {
                        "columns": [
                            {
                                "span": 12,
                                "blocks": [{"kind": "html", "html": "<img onerror=x>"}],
                            }
                        ]
                    }
                ],
            },
        }
        provider, patched = self.scripted(bad, {"outcome": "view", "recipe": VIEW})
        with patched:
            response = self.post(self.body())
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.json()["recipe"], VIEW)
        self.assertEqual([call[0] for call in provider.calls], ["compose", "repair"])
        _, answer, errors = provider.calls[1]
        self.assertEqual(answer, bad)
        self.assertTrue(errors)

    def test_an_answer_that_stays_bad_never_reaches_the_browser(self):
        bad = {"outcome": "view", "recipe": {"title": "<script>alert(1)</script>"}}
        provider, patched = self.scripted(bad, bad)
        with patched:
            response = self.post(self.body())
        self.assertEqual(response.status_code, status.HTTP_502_BAD_GATEWAY)
        self.assertEqual(response.json()["reason"], "invalid_answer")
        self.assertNotIn("script", response.content.decode())
        self.assertEqual(len(provider.calls), 2)

    def test_a_provider_failure_says_so_without_details(self):
        failure = ProviderError("Bearer sk-secret was refused by llm.internal")
        _, patched = self.scripted(failure)
        with patched:
            response = self.post(self.body())
        self.assertEqual(response.status_code, status.HTTP_502_BAD_GATEWAY)
        self.assertEqual(response.json()["reason"], "provider_unavailable")
        self.assertNotIn("sk-secret", response.content.decode())
        self.assertNotIn("llm.internal", response.content.decode())

    def test_a_recipe_on_a_refusal_is_dropped(self):
        _, patched = self.scripted({"outcome": "unrelated", "recipe": VIEW})
        with patched:
            data = self.post(self.body()).json()
        self.assertEqual(data["outcome"], "unrelated")
        self.assertIsNone(data["recipe"])

    # Which provider the settings pick

    @override_settings(GENERATIVE_VIEW_PROVIDER="auto", GENERATIVE_VIEW_API_KEY="")
    def test_without_a_key_the_simulator_answers(self):
        self.assertEqual(self.post(self.body()).json()["provider"], "simulated")

    @override_settings(
        GENERATIVE_VIEW_PROVIDER="auto",
        GENERATIVE_VIEW_API_KEY="test-key",
        GENERATIVE_VIEW_MODEL="test-model",
    )
    def test_with_a_key_the_model_is_called(self):
        target = "care.generative_view.providers.openai_compatible.requests.post"
        with patch(target) as post:
            post.return_value.status_code = 200
            post.return_value.json.return_value = {
                "choices": [
                    {"message": {"content": '{"outcome":"unclear","recipe":null}'}}
                ]
            }
            data = self.post(self.body()).json()
        self.assertEqual(data["provider"], "openai_compatible")
        self.assertEqual(data["model"], "test-model")
        self.assertEqual(data["outcome"], "unclear")
        self.assertEqual(post.call_count, 1)

    def test_the_log_never_holds_what_was_typed(self):
        secret = "Show vitals for Asha Kumari of ward nine"
        with self.assertLogs("care.generative_view", level="INFO") as logs:
            self.post(self.body(secret))
        text = "\n".join(logs.output)
        self.assertIn("outcome=view", text)
        self.assertNotIn("Asha", text)
