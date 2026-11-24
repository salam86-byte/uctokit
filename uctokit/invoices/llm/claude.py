"""Přímé napojení na Claude API (Anthropic Messages API).

Proč ne přes :class:`~.providers.OpenAICompatProvider`: nové modely Claude přes
OpenAI rozhraní odmítnou ``temperature: 0`` i ``response_format: json_object``
(HTTP 400) a Anthropic tu vrstvu pro ostrý provoz nedoporučuje.

Teplota se neposílá vůbec (modely 4.7+ ji odmítají); stálost výsledku zajišťuje
schéma (``output_config.format``).
"""

from __future__ import annotations

from .cloud import MAX_IMAGE_BYTES, MAX_TOKENS, CloudError, CloudProvider, encode_image
from .prompts import INVOICE_SCHEMA

__all__ = ["ClaudeError", "ClaudeProvider", "INVOICE_SCHEMA", "MAX_IMAGE_BYTES"]

API_VERSION = "2026-10-21"


class ClaudeError(CloudError):
    """Claude API odmítlo nebo nedokončilo dotaz (text je pro člověka, bez klíče)."""


class ClaudeProvider(CloudProvider):
    """Claude (``claude-haiku-5-5``, ``claude-sonnet-5-5``, ``claude-opus-5-5``…).

    Všechny tyto modely umí obrázky, takže ``vision_model`` je nepovinný (jiný
    model na skeny a fotky); bez něj čte obrázky tentýž model.
    """

    service = "Claude"
    example_model = "claude-haiku-5-5"
    default_url = "https://api.anthropic.com"
    path = "/v1/messages"
    error = ClaudeError
    retry_status = frozenset({429, 500, 503, 529})
    hints = {
        401: "neplatný API klíč",
        402: "na účtu Anthropic není kredit",
        403: "klíč na tenhle model nemá oprávnění",
        404: "model neexistuje – zkontroluj jeho název",
        413: "doklad je pro AI moc velký",
        429: "překročený limit dotazů nebo útraty",
        529: "služba je přetížená – zkus to později",
    }

    def headers(self) -> dict:
        return {
            "x-api-key": self.endpoint.api_key,
            "anthropic-version": API_VERSION,
            "content-type": "application/json",
        }

    def body(self, model, system, user, images, *, effort, schema) -> dict:
        content = []                                            # obrázky před textem
        for image in images:
            media_type, data = encode_image(image)
            content.append({"type": "image", "source": {
                "type": "base64", "media_type": media_type, "data": data}})
        content.append({"type": "text", "text": user})
        output_config: dict = {"effort": effort}
        if schema is not None:                                  # jiné dotazy mají jiná pole
            output_config["format"] = {"type": "json_schema", "schema": schema}
        return {
            "model": model,
            "max_tokens": MAX_TOKENS,
            "system": system,
            "messages": [{"role": "user", "content": content}],
            "output_config": output_config,
        }

    def read(self, data: dict) -> tuple[str, int, int]:
        usage = data.get("usage") or {}
        tokens_in = sum(int(usage.get(k) or 0) for k in (
            "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
        # Před textem bývají bloky přemýšlení – vybírá se podle typu, ne podle pořadí.
        text = "".join(b.get("text", "") for b in data.get("content") or [] if b.get("type") == "text")
        return text, tokens_in, int(usage.get("output_tokens") or 0)

    def check(self, data: dict) -> None:
        reason = data.get("stop_reason")
        if reason == "refusal":
            raise ClaudeError("Claude dokument odmítl zpracovat (bezpečnostní filtr).")
        if reason == "max_tokens":
            raise ClaudeError("Claude odpověď nedokončil (moc dlouhá).")
