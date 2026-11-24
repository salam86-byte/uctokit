"""Přímé napojení na Claude API (Anthropic Messages API).

Proč ne přes :class:`~.providers.OpenAICompatProvider`: nové modely Claude přes
OpenAI rozhraní odmítnou ``temperature: 0`` i ``response_format: json_object``
(HTTP 400) a Anthropic tu vrstvu pro ostrý provoz nedoporučuje.

Volá se přes ``requests`` (už závislost jádra), ne přes balík ``anthropic`` –
jde o jediný dotaz a knihovna má zůstat malá. Teplota se neposílá vůbec (modely
4.7+ ji odmítají); stálost výsledku zajišťuje schéma (``output_config.format``).

``usage`` sčítá tokeny za život poskytovatele, tj. za jeden doklad – pipeline je
předá v ``result.notes["llm_usage"]``, ať aplikace ví, co čtení stálo.
"""

from __future__ import annotations

import base64
import io
import json
import time

from .base import LLMEndpoint
from .prompts import FIELD_KEYS, SYSTEM_PROMPT

DEFAULT_URL = "https://api.anthropic.com"
API_VERSION = "2026-10-21"
# Strop odpovědi i s přemýšlením; účtuje se jen to, co model opravdu napíše.
MAX_TOKENS = 8000
# API bere obrázek do 5 MB (v base64 je o třetinu větší) – větší se převede na JPEG.
MAX_IMAGE_BYTES = 3_500_000
RETRY_STATUS = {429, 500, 503, 529}
MAX_RETRY_DELAY = 10.0

# Částka jako text („13000.00“), ne číslo – peníze nesmí projít přes float.
INVOICE_SCHEMA = {
    "type": "object",
    "properties": {
        key: {"anyOf": [{"type": "string"}, {"type": "null"}]} for key in FIELD_KEYS
    },
    "required": list(FIELD_KEYS),
    "additionalProperties": False,
}

_HINTS = {
    401: "neplatný API klíč",
    402: "na účtu Anthropic není kredit",
    403: "klíč na tenhle model nemá oprávnění",
    404: "model neexistuje – zkontroluj jeho název",
    413: "doklad je pro AI moc velký",
    429: "překročený limit dotazů nebo útraty",
    529: "služba je přetížená – zkus to později",
}


class ClaudeError(RuntimeError):
    """Claude API odmítlo nebo nedokončilo dotaz (text je pro člověka, bez klíče)."""


def _media_type(image: bytes) -> str:
    if image.startswith(b"\x89PNG"):
        return "image/png"
    if image.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if image[:4] == b"RIFF" and image[8:12] == b"WEBP":
        return "image/webp"
    if image[:4] == b"GIF8":
        return "image/gif"
    return ""


def _image_block(image: bytes) -> dict:
    media_type = _media_type(image)
    if not media_type or len(image) > MAX_IMAGE_BYTES:
        # HEIC, TIFF… nebo moc velké PNG: JPEG v rozumné velikosti.
        from PIL import Image

        from ..images import to_jpeg, to_rgb

        picture = to_rgb(Image.open(io.BytesIO(image)))
        picture.thumbnail((2400, 2400))
        image, media_type = to_jpeg(picture), "image/jpeg"
    return {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": media_type,
            "data": base64.b64encode(image).decode("ascii"),
        },
    }


class ClaudeProvider:
    """Claude (``claude-haiku-5-5``, ``claude-sonnet-5-5``, ``claude-opus-5-5``…).

    Všechny tyto modely umí obrázky, takže ``vision_model`` je nepovinný (jiný
    model na skeny a fotky); bez něj čte obrázky tentýž model.
    """

    def __init__(self, endpoint: LLMEndpoint):
        self.endpoint = endpoint
        self.usage = {"calls": 0, "input_tokens": 0, "output_tokens": 0}

    @property
    def supports_vision(self) -> bool:
        return True

    @property
    def url(self) -> str:
        base = (self.endpoint.base_url or DEFAULT_URL).strip().rstrip("/")
        if base.endswith("/v1"):
            base = base[:-3]
        if not base.startswith("https://") and not base.startswith(("http://localhost", "http://127.0.0.1")):
            raise ClaudeError("Adresa Claude API musí začínat https:// – klíč by šel po síti nešifrovaně.")
        return base + "/v1/messages"

    @property
    def effort(self) -> str:
        """Jak moc přemýšlet. Vypnout to u všech modelů nejde, „low“ je minimum."""
        return self.endpoint.effort or ("low" if self.endpoint.disable_thinking else "medium")

    def complete_json(
        self, *, system: str, user: str, images: list[bytes] | None = None
    ) -> dict:
        from .providers import parse_model_json

        content = [_image_block(i) for i in images or []]       # obrázky před textem
        content.append({"type": "text", "text": user})
        output_config: dict = {"effort": self.effort}
        if system == SYSTEM_PROMPT:                             # jiné dotazy mají jiná pole
            output_config["format"] = {"type": "json_schema", "schema": INVOICE_SCHEMA}
        text = self._ask(self._model(bool(images)), system, content, output_config)
        answer = parse_model_json(text)
        if not answer:
            raise ClaudeError("Claude nevrátil čitelnou odpověď (JSON).")
        return answer

    def probe(self) -> str:
        return self._probe(self._model(False))

    def probe_vision(self) -> str:
        return self._probe(self._model(True))

    # --- síť ---------------------------------------------------------------

    def _model(self, vision: bool) -> str:
        return (self.endpoint.vision_model if vision else "") or self.endpoint.model

    def _probe(self, model: str) -> str:
        return self._ask(model, "Test spojení.",
                         [{"type": "text", "text": "Odpověz jediným slovem OK."}], {"effort": "low"})

    def _ask(self, model: str, system: str, content: list[dict], output_config: dict) -> str:
        import requests  # líný import – jádro ho nepotřebuje, dokud AI neběží

        if not model:
            raise ClaudeError("Není vyplněný model Claude (např. claude-haiku-5-5).")
        if not self.endpoint.api_key:
            raise ClaudeError("Chybí API klíč Claude.")
        body = {
            "model": model,
            "max_tokens": MAX_TOKENS,
            "system": system,
            "messages": [{"role": "user", "content": content}],
            "output_config": output_config,
        }
        headers = {
            "x-api-key": self.endpoint.api_key,
            "anthropic-version": API_VERSION,
            "content-type": "application/json",
        }
        for attempt in range(2):
            response = requests.post(self.url, json=body, headers=headers, timeout=self.endpoint.timeout)
            if response.status_code == 200:
                return self._text(response.json())
            if response.status_code not in RETRY_STATUS or attempt:
                break
            time.sleep(_retry_delay(response))
        raise ClaudeError(_describe(response))

    def _text(self, data: dict) -> str:
        usage = data.get("usage") or {}
        self.usage["calls"] += 1
        self.usage["input_tokens"] += sum(int(usage.get(k) or 0) for k in (
            "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
        self.usage["output_tokens"] += int(usage.get("output_tokens") or 0)
        reason = data.get("stop_reason")
        if reason == "refusal":
            raise ClaudeError("Claude dokument odmítl zpracovat (bezpečnostní filtr).")
        if reason == "max_tokens":
            raise ClaudeError("Claude odpověď nedokončil (moc dlouhá).")
        # Před textem bývají bloky přemýšlení – vybírá se podle typu, ne podle pořadí.
        return "".join(b.get("text", "") for b in data.get("content") or [] if b.get("type") == "text")


def _retry_delay(response) -> float:
    try:
        delay = float(response.headers.get("retry-after") or 2)
    except (TypeError, ValueError):
        delay = 2.0
    return min(max(delay, 0.0), MAX_RETRY_DELAY)


def _describe(response) -> str:
    """Chyba pro člověka: kód, rada a co řeklo API (nikdy ne hlavičky s klíčem)."""
    detail = ""
    try:
        detail = str(((response.json() or {}).get("error") or {}).get("message") or "")
    except (ValueError, json.JSONDecodeError, AttributeError):
        pass
    hint = _HINTS.get(response.status_code, "")
    return f"Claude API vrátilo chybu {response.status_code}" + "".join(
        f": {x}" for x in (hint, detail[:200]) if x)
