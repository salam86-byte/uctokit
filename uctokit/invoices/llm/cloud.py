"""Společný základ přímých napojení na placená AI (Claude, OpenAI).

Volá se přes ``requests`` (už závislost jádra), ne přes balíky ``anthropic``
a ``openai`` – jde o jediný dotaz a knihovna má zůstat malá. Klíč odejde jen po
https a nikdy se neobjeví v chybě.

``usage`` sčítá tokeny za život poskytovatele, tj. za jeden doklad, a
``usage_by_model`` je dělí podle modelu (každý stojí jinak) – pipeline je předá
v ``result.notes``, ať aplikace ví, co čtení stálo.
"""

from __future__ import annotations

import base64
import io
import json
import time

from .base import LLMEndpoint
from .prompts import schema_for

# Strop odpovědi i s přemýšlením; účtuje se jen to, co model opravdu napíše.
MAX_TOKENS = 8000
# Claude bere obrázek do 5 MB (v base64 je o třetinu větší) – větší se převede na JPEG.
MAX_IMAGE_BYTES = 3_500_000
MAX_RETRY_DELAY = 10.0


class CloudError(RuntimeError):
    """AI odmítla nebo nedokončila dotaz (text je pro člověka, bez klíče)."""


def media_type_of(image: bytes) -> str:
    if image.startswith(b"\x89PNG"):
        return "image/png"
    if image.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if image[:4] == b"RIFF" and image[8:12] == b"WEBP":
        return "image/webp"
    if image[:4] == b"GIF8":
        return "image/gif"
    return ""


def encode_image(image: bytes) -> tuple[str, str]:
    """(typ, base64). HEIC, TIFF… nebo moc velké PNG: JPEG v rozumné velikosti."""
    media_type = media_type_of(image)
    if not media_type or len(image) > MAX_IMAGE_BYTES:
        from PIL import Image

        from ..images import to_jpeg, to_rgb

        picture = to_rgb(Image.open(io.BytesIO(image)))
        picture.thumbnail((2400, 2400))
        image, media_type = to_jpeg(picture), "image/jpeg"
    return media_type, base64.b64encode(image).decode("ascii")


def retry_delay(response) -> float:
    try:
        delay = float(response.headers.get("retry-after") or 2)
    except (TypeError, ValueError):
        delay = 2.0
    return min(max(delay, 0.0), MAX_RETRY_DELAY)


class CloudProvider:
    """Jeden placený poskytovatel. Potomek řekne adresu, hlavičky, tělo a čtení odpovědi."""

    service = ""                    # jak se jmenuje pro člověka
    example_model = ""
    default_url = ""
    error = CloudError
    hints: dict[int, str] = {}
    retry_status: frozenset[int] = frozenset()

    def __init__(self, endpoint: LLMEndpoint):
        self.endpoint = endpoint
        self.usage = {"calls": 0, "input_tokens": 0, "output_tokens": 0}
        self.usage_by_model: dict[str, dict] = {}

    # --- potomek -------------------------------------------------------------

    path = ""

    def headers(self) -> dict:
        raise NotImplementedError

    def body(self, model: str, system: str, user: str, images: list[bytes], *,
             effort: str, schema: dict | None) -> dict:
        raise NotImplementedError

    def read(self, data: dict) -> tuple[str, int, int]:
        """Text odpovědi a tokeny (vstup, výstup). Nedokončená odpověď = výjimka
        až po započtení tokenů – proto ji vyhazuje :meth:`check`."""
        raise NotImplementedError

    def check(self, data: dict) -> None:
        raise NotImplementedError

    # --- rozhraní LLMProvider ------------------------------------------------

    @property
    def supports_vision(self) -> bool:
        return self.endpoint.supports_vision

    @property
    def supports_text(self) -> bool:
        return self.endpoint.supports_text

    @property
    def url(self) -> str:
        base = (self.endpoint.base_url or self.default_url).strip().rstrip("/")
        if base.endswith("/v1"):
            base = base[:-3]
        if not base.startswith("https://") and not base.startswith(("http://localhost", "http://127.0.0.1")):
            raise self.error(f"Adresa {self.service} API musí začínat https:// – klíč by šel po síti nešifrovaně.")
        return base + self.path

    @property
    def effort(self) -> str:
        """Jak moc přemýšlet. Vypnout to u všech modelů nejde, „low“ je minimum."""
        return self.endpoint.effort or ("low" if self.endpoint.disable_thinking else "medium")

    def complete_json(
        self, *, system: str, user: str, images: list[bytes] | None = None
    ) -> dict:
        from .providers import parse_model_json

        text = self._ask(self._model(bool(images)), system, user, list(images or []),
                         effort=self.effort, schema=schema_for(system))
        answer = parse_model_json(text)
        if not answer:
            raise self.error(f"{self.service} nevrátil čitelnou odpověď (JSON).")
        return answer

    def probe(self) -> str:
        return self._probe(self._model(False))

    def probe_vision(self) -> str:
        return self._probe(self._model(True))

    # --- síť -----------------------------------------------------------------

    def _model(self, vision: bool) -> str:
        return (self.endpoint.vision_model if vision else "") or self.endpoint.model

    def _probe(self, model: str) -> str:
        return self._ask(model, "Test spojení.", "Odpověz jediným slovem OK.", [],
                         effort="low", schema=None)

    def _ask(self, model, system, user, images, *, effort, schema) -> str:
        import requests  # líný import – jádro ho nepotřebuje, dokud AI neběží

        if not model:
            raise self.error(f"Není vyplněný model {self.service} (např. {self.example_model}).")
        if not self.endpoint.api_key:
            raise self.error(f"Chybí API klíč {self.service}.")
        body = self.body(model, system, user, images, effort=effort, schema=schema)
        for attempt in range(2):
            response = requests.post(self.url, json=body, headers=self.headers(),
                                     timeout=self.endpoint.timeout)
            if response.status_code == 200:
                data = response.json()
                text, tokens_in, tokens_out = self.read(data)
                self._count(model, tokens_in, tokens_out)
                self.check(data)
                return text
            if attempt or not self.can_retry(response):
                break
            time.sleep(retry_delay(response))
        raise self.error(self.describe(response))

    def can_retry(self, response) -> bool:
        return response.status_code in self.retry_status

    def _count(self, model: str, tokens_in: int, tokens_out: int) -> None:
        mine = self.usage_by_model.setdefault(
            model, {"calls": 0, "input_tokens": 0, "output_tokens": 0})
        for target in (self.usage, mine):
            target["calls"] += 1
            target["input_tokens"] += tokens_in
            target["output_tokens"] += tokens_out

    def describe(self, response) -> str:
        """Chyba pro člověka: kód, rada a co řeklo API (nikdy ne hlavičky s klíčem)."""
        detail = str(self.error_body(response).get("message") or "")
        # Některá API v hlášce opíšou klíč (byť zkrácený) – do dokladu ani logu nepatří.
        if "key" in detail.lower() and response.status_code == 401:
            detail = ""
        hint = self.hint(response)
        return f"{self.service} API vrátilo chybu {response.status_code}" + "".join(
            f": {x}" for x in (hint, detail[:200]) if x)

    def hint(self, response) -> str:
        return self.hints.get(response.status_code, "")

    @staticmethod
    def error_body(response) -> dict:
        try:
            error = (response.json() or {}).get("error")
        except (ValueError, json.JSONDecodeError, AttributeError):
            return {}
        return error if isinstance(error, dict) else {}
