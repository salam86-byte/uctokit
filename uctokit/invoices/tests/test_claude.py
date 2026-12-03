"""Přímé napojení na Claude API – bez sítě, požadavek i odpověď se podvrhnou."""

import io
import unittest
from unittest import mock

from uctokit.invoices import SourceDocument, extract
from uctokit.invoices.llm import LLMConfig, LLMEndpoint, LLMInvoiceExtractor, build_provider
from uctokit.invoices.llm.claude import INVOICE_SCHEMA, MAX_IMAGE_BYTES, ClaudeError, ClaudeProvider
from uctokit.invoices.llm.prompts import FIELD_KEYS, SYSTEM_PROMPT
from uctokit.invoices.llm.providers import FallbackProvider, OpenAICompatProvider
from uctokit.invoices.pipeline import ExtractionConfig

KEY = "vymysleny-klic"
PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 20
JPEG = b"\xff\xd8\xff" + b"x" * 20


class Response:
    def __init__(self, text='{"supplier_name": "Vymyšlené stavebniny"}', *, status=200, stop="end_turn",
                 content=None, error=None, headers=None):
        self.status_code = status
        self.headers = headers or {}
        self._data = {"error": {"message": error}} if error is not None else {
            "stop_reason": stop,
            "content": content if content is not None else [
                {"type": "thinking", "thinking": "", "signature": "x"}, {"type": "text", "text": text}],
            "usage": {"input_tokens": 1000, "output_tokens": 200},
        }

    def json(self):
        return self._data


def provider(**kwargs):
    return ClaudeProvider(LLMEndpoint(**{"base_url": "", "model": "claude-haiku-5-5", "api_key": KEY,
                                         "api": "claude", **kwargs}))


def ask(prov, response=None, **kwargs):
    with mock.patch("requests.post", return_value=response or Response()) as post:
        answer = prov.complete_json(**{"system": SYSTEM_PROMPT, "user": "u", **kwargs})
    return answer, post


class RequestTests(unittest.TestCase):
    def test_native_request_without_parameters_new_models_reject(self):
        answer, post = ask(provider())
        self.assertEqual(answer, {"supplier_name": "Vymyšlené stavebniny"})
        self.assertEqual(post.call_args.args[0], "https://api.anthropic.com/v1/messages")
        headers, body = post.call_args.kwargs["headers"], post.call_args.kwargs["json"]
        self.assertEqual(headers["x-api-key"], KEY)
        self.assertIn("anthropic-version", headers)
        for banned in ("temperature", "top_p", "top_k", "response_format", "thinking", "chat_template_kwargs"):
            self.assertNotIn(banned, body)
        self.assertEqual(body["system"], SYSTEM_PROMPT)
        self.assertEqual(body["output_config"]["format"], {"type": "json_schema", "schema": INVOICE_SCHEMA})

    def test_schema_has_all_fields_and_amount_is_text(self):
        # v0.19.0: vedle polí i druh dokumentu (kinds.py).
        self.assertEqual(INVOICE_SCHEMA["required"], [*FIELD_KEYS, "document_kind", "buyer_name", "buyer_ico"])
        self.assertFalse(INVOICE_SCHEMA["additionalProperties"])
        self.assertEqual(INVOICE_SCHEMA["properties"]["total_amount"]["anyOf"][0], {"type": "string"})

    def test_other_question_has_no_invoice_schema(self):
        _, post = ask(provider(), Response('{"account": "1111111111/0100"}'), system="Jiná otázka.")
        self.assertNotIn("format", post.call_args.kwargs["json"]["output_config"])

    def test_effort(self):
        for kwargs, effort in (({"disable_thinking": True}, "low"), ({}, "medium"), ({"effort": "high"}, "high")):
            _, post = ask(provider(**kwargs))
            self.assertEqual(post.call_args.kwargs["json"]["output_config"]["effort"], effort)

    def test_images_first_with_right_type_and_vision_model(self):
        _, post = ask(provider(vision_model="claude-sonnet-5-5"), images=[PNG, JPEG])
        body = post.call_args.kwargs["json"]
        self.assertEqual(body["model"], "claude-sonnet-5-5")
        content = body["messages"][0]["content"]
        self.assertEqual([c["type"] for c in content], ["image", "image", "text"])
        self.assertEqual([c["source"]["media_type"] for c in content[:2]], ["image/png", "image/jpeg"])

    def test_same_model_reads_images_without_vision_model(self):
        _, post = ask(provider(), images=[PNG])
        self.assertEqual(post.call_args.kwargs["json"]["model"], "claude-haiku-5-5")
        self.assertTrue(provider().supports_vision)

    def test_big_or_unknown_image_becomes_smaller_jpeg(self):
        from PIL import Image

        import os

        big = Image.frombytes("RGB", (1500, 1500), os.urandom(1500 * 1500 * 3))
        out = io.BytesIO()
        big.save(out, format="PNG")
        self.assertGreater(len(out.getvalue()), MAX_IMAGE_BYTES)
        tiff = io.BytesIO()
        Image.new("RGB", (20, 20)).save(tiff, format="TIFF")
        for image in (out.getvalue(), tiff.getvalue()):
            _, post = ask(provider(), images=[image])
            source = post.call_args.kwargs["json"]["messages"][0]["content"][0]["source"]
            self.assertEqual(source["media_type"], "image/jpeg")

    def test_key_never_over_plain_http(self):
        with self.assertRaisesRegex(ClaudeError, "https"):
            ask(provider(base_url="http://proxy.vymyslena.test"))
        _, post = ask(provider(base_url="https://proxy.vymyslena.test/v1/"))
        self.assertEqual(post.call_args.args[0], "https://proxy.vymyslena.test/v1/messages")

    def test_missing_key_or_model_says_so_without_request(self):
        for kwargs, text in (({"api_key": ""}, "klíč"), ({"model": ""}, "model")):
            with mock.patch("requests.post") as post, self.assertRaisesRegex(ClaudeError, text):
                provider(**kwargs).complete_json(system="s", user="u")
            post.assert_not_called()


class ResponseTests(unittest.TestCase):
    def test_refusal_truncation_and_nonsense_are_errors_not_empty_result(self):
        for response in (Response(stop="refusal", content=[]), Response(stop="max_tokens"), Response("nic")):
            with self.assertRaises(ClaudeError):
                ask(provider(), response)

    def test_error_explains_and_never_contains_key(self):
        for status, text in ((401, "neplatný API klíč"), (404, "model neexistuje"), (402, "kredit")):
            with self.assertRaises(ClaudeError) as caught:
                ask(provider(), Response(status=status, error="detail"))
            self.assertIn(text, str(caught.exception))
            self.assertIn("detail", str(caught.exception))
            self.assertNotIn(KEY, str(caught.exception))

    def test_overload_is_retried_once(self):
        with mock.patch("requests.post", side_effect=[Response(status=529, error="x"), Response()]) as post, \
                mock.patch("time.sleep") as sleep:
            provider().complete_json(system="s", user="u")
        self.assertEqual(post.call_count, 2)
        sleep.assert_called_once()
        with mock.patch("requests.post", return_value=Response(status=429, error="x", headers={"retry-after": "600"})) \
                as post, mock.patch("time.sleep") as sleep, self.assertRaises(ClaudeError):
            provider().complete_json(system="s", user="u")
        self.assertEqual(post.call_count, 2)
        self.assertLessEqual(sleep.call_args.args[0], 10)          # doklad nesmí viset

    def test_bad_key_is_not_retried(self):
        with mock.patch("requests.post", return_value=Response(status=401, error="x")) as post, \
                self.assertRaises(ClaudeError):
            provider().complete_json(system="s", user="u")
        self.assertEqual(post.call_count, 1)

    def test_probe(self):
        with mock.patch("requests.post", return_value=Response("OK")):
            self.assertEqual(provider().probe(), "OK")
            self.assertEqual(provider().probe_vision(), "OK")

    def test_usage_adds_up(self):
        prov = provider()
        ask(prov)
        ask(prov)
        self.assertEqual(prov.usage, {"calls": 2, "input_tokens": 2000, "output_tokens": 400})


class BuildTests(unittest.TestCase):
    def test_kind_by_api_and_default_stays_openai(self):
        self.assertIsInstance(build_provider(LLMConfig((LLMEndpoint("http://x/v1", "m"),))), OpenAICompatProvider)
        endpoint = LLMEndpoint("", "claude-haiku-5-5", api_key=KEY, api="claude")
        self.assertIsInstance(build_provider(LLMConfig((endpoint,))), ClaudeProvider)
        self.assertTrue(LLMConfig((endpoint,)).supports_vision)
        mixed = build_provider(LLMConfig((endpoint, LLMEndpoint("http://x/v1", "m"))))
        self.assertIsInstance(mixed, FallbackProvider)
        self.assertEqual(mixed.usage["calls"], 0)
        with self.assertRaises(ValueError):
            build_provider(LLMConfig((LLMEndpoint("", "m", api="neznamé"),)))

    def test_pipeline_reports_usage_and_keeps_decimal_amount(self):
        import json
        from decimal import Decimal

        answer = {k: None for k in FIELD_KEYS} | {
            "supplier_name": "Vymyšlené stavebniny s.r.o.", "supplier_ico": "12345679", "total_amount": "13000.10"}
        text = ("Faktura 2026001\nDodavatel: Vymyšlené stavebniny s.r.o.\nIČO: 12345679\n"
                "Celkem k úhradě: 13 000,10 Kč\nDatum vystavení: 1. 11. 2026")
        prov = provider()
        with mock.patch("requests.post", return_value=Response(json.dumps(answer))), \
                mock.patch("uctokit.invoices.pdf_text.extract_text", return_value=text):
            result = extract(SourceDocument(filename="f.pdf", content=b"%PDF-1.4"), ExtractionConfig(),
                             llm=LLMInvoiceExtractor(prov))
        self.assertEqual(result.notes["llm_usage"]["calls"], 1)
        self.assertEqual(result.invoice.total_amount.value, Decimal("13000.10"))


if __name__ == "__main__":
    unittest.main()
