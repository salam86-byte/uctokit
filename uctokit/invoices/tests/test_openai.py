"""Přímé napojení na OpenAI a dělba práce mezi endpointy – bez sítě."""

import unittest
from unittest import mock

from uctokit.invoices.llm import LLMConfig, LLMEndpoint, build_provider
from uctokit.invoices.llm.openai import OpenAIError, OpenAIProvider
from uctokit.invoices.llm.prompts import (
    INVOICE_SCHEMA,
    RECEIPT_KEYS,
    RECEIPT_SCHEMA,
    RECEIPT_SYSTEM,
    SYSTEM_PROMPT,
    schema_for,
)

KEY = "vymysleny-klic"
JPEG = b"\xff\xd8\xff" + b"x" * 20


class Response:
    def __init__(self, text='{"supplier_name": "Vymyšlené stavebniny"}', *, status=200, finish="stop",
                 refusal=None, error=None):
        self.status_code = status
        self.headers = {}
        self._data = {"error": error} if error is not None else {
            "choices": [{"finish_reason": finish, "message": {"content": text, "refusal": refusal}}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 200},
        }

    def json(self):
        return self._data


def provider(**kwargs):
    return OpenAIProvider(LLMEndpoint(**{"base_url": "", "model": "gpt-6-luna", "api_key": KEY,
                                         "api": "openai-cloud", **kwargs}))


def ask(prov, response=None, **kwargs):
    with mock.patch("requests.post", return_value=response or Response()) as post:
        answer = prov.complete_json(**{"system": SYSTEM_PROMPT, "user": "u", **kwargs})
    return answer, post


class RequestTests(unittest.TestCase):
    def test_request_with_schema_and_without_rejected_parameters(self):
        answer, post = ask(provider(disable_thinking=True))
        self.assertEqual(answer, {"supplier_name": "Vymyšlené stavebniny"})
        self.assertEqual(post.call_args.args[0], "https://api.openai.com/v1/chat/completions")
        body = post.call_args.kwargs["json"]
        self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], f"Bearer {KEY}")
        for banned in ("temperature", "top_p", "max_tokens", "chat_template_kwargs"):
            self.assertNotIn(banned, body)
        self.assertIs(body["store"], False)
        self.assertEqual(body["reasoning_effort"], "low")
        self.assertEqual(body["response_format"]["json_schema"]["schema"], INVOICE_SCHEMA)
        self.assertIs(body["response_format"]["json_schema"]["strict"], True)

    def test_images_go_first_in_high_detail_to_vision_model(self):
        _, post = ask(provider(vision_model="gpt-6.2-sol"), images=[JPEG])
        body = post.call_args.kwargs["json"]
        self.assertEqual(body["model"], "gpt-6.2-sol")
        image, text = body["messages"][1]["content"]
        self.assertTrue(image["image_url"]["url"].startswith("data:image/jpeg;base64,"))
        self.assertEqual((image["image_url"]["detail"], text["type"]), ("high", "text"))

    def test_other_question_has_no_schema_and_strict_schema_rules(self):
        _, post = ask(provider(), system="Jiná otázka.")
        self.assertNotIn("response_format", post.call_args.kwargs["json"])
        self.assertIs(schema_for(RECEIPT_SYSTEM), RECEIPT_SCHEMA)
        # Přísný režim: všechna pole povinná, žádná navíc – i uvnitř seznamu.
        for schema in (INVOICE_SCHEMA, RECEIPT_SCHEMA, RECEIPT_SCHEMA["properties"]["vat_lines"]["items"]):
            self.assertEqual(set(schema["required"]), set(schema["properties"]))
            self.assertFalse(schema["additionalProperties"])
        self.assertEqual(list(RECEIPT_SCHEMA["properties"]), list(RECEIPT_KEYS))

    def test_key_never_over_plain_http(self):
        with self.assertRaisesRegex(OpenAIError, "https"):
            ask(provider(base_url="http://proxy.vymyslena.test/v1"))
        _, post = ask(provider(base_url="https://eu.api.openai.com/v1"))
        self.assertEqual(post.call_args.args[0], "https://eu.api.openai.com/v1/chat/completions")

    def test_missing_key_says_so_without_request(self):
        with mock.patch("requests.post") as post, self.assertRaisesRegex(OpenAIError, "klíč"):
            provider(api_key="").complete_json(system="s", user="u")
        post.assert_not_called()


class ResponseTests(unittest.TestCase):
    def test_refusal_truncation_and_nonsense_are_errors(self):
        for response in (Response(refusal="ne"), Response(finish="content_filter"),
                         Response(finish="length"), Response("nic"), Response(None)):
            with self.assertRaises(OpenAIError):
                ask(provider(), response)

    def test_no_credit_is_not_retried_but_rate_limit_is(self):
        for code in ("insufficient_quota", "project_spend_limit_exceeded"):
            with mock.patch("requests.post", return_value=Response(status=429, error={"code": code, "message": "x"})) \
                    as post, self.assertRaisesRegex(OpenAIError, "kredit"):
                provider().complete_json(system="s", user="u")
            self.assertEqual(post.call_count, 1)
        slow = Response(status=429, error={"code": "rate_limit_exceeded", "message": "x"})
        with mock.patch("requests.post", side_effect=[slow, Response()]) as post, mock.patch("time.sleep"):
            provider().complete_json(system="s", user="u")
        self.assertEqual(post.call_count, 2)

    def test_error_never_repeats_key(self):
        response = Response(status=401, error={"message": f"Incorrect API key provided: {KEY}"})
        with self.assertRaises(OpenAIError) as caught:
            ask(provider(), response)
        self.assertIn("neplatný API klíč", str(caught.exception))
        self.assertNotIn(KEY, str(caught.exception))

    def test_usage(self):
        prov = provider(vision_model="gpt-6.2-sol")
        ask(prov)
        ask(prov, images=[JPEG])
        self.assertEqual(prov.usage, {"calls": 2, "input_tokens": 2000, "output_tokens": 400})
        self.assertEqual({m: u["calls"] for m, u in prov.usage_by_model.items()},
                         {"gpt-6-luna": 1, "gpt-6.2-sol": 1})


class RoutingTests(unittest.TestCase):
    """Text na vlastním serveru, fotky Claude, záloha OpenAI."""

    def setUp(self):
        self.config = LLMConfig((
            LLMEndpoint("http://dgx.vymyslena.test/v1", "qwen", purpose="text"),
            LLMEndpoint("", "claude-sonnet-5-5", api_key=KEY, api="claude", purpose="images"),
            LLMEndpoint("", "gpt-6-luna", api_key=KEY, api="openai-cloud"),
        ))

    def test_text_and_images_go_each_elsewhere_and_fall_back(self):
        urls = []

        def post(url, **kwargs):
            urls.append(url.split("/")[2])
            raise ConnectionError("mimo provoz")

        prov = build_provider(self.config)
        for images in (None, [JPEG]):
            with mock.patch("requests.post", side_effect=post), self.assertRaises(ConnectionError):
                prov.complete_json(system="s", user="u", images=images)
        self.assertEqual(urls, ["dgx.vymyslena.test", "api.openai.com",
                                "api.anthropic.com", "api.openai.com"])
        self.assertEqual(len(prov.failures), 3)
        self.assertIn("qwen: mimo provoz", prov.failures)

    def test_images_only_endpoint_never_gets_text(self):
        prov = build_provider(LLMConfig((self.config.endpoints[1],)))
        with mock.patch("requests.post") as post:
            self.assertEqual(prov.complete_json(system="s", user="u"), {})
        post.assert_not_called()
        self.assertTrue(prov.supports_vision)
        self.assertFalse(LLMEndpoint("", "m", api="claude", purpose="text").supports_vision)
