"""Konkrétní LLM klienti.

:class:`OpenAICompatProvider` mluví OpenAI-kompatibilním chat rozhraním
(``/chat/completions``) – to umí lokální SGLang, Ollama (``/v1``), vLLM i cloud.
Vision jde stejným kanálem přes ``image_url`` s data-URI. ``requests`` je jediná
externí závislost a importuje se líně.
"""

from __future__ import annotations

import base64
import json
import re

from .base import LLMEndpoint, LLMProvider

_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)


def parse_model_json(content: str) -> dict:
    """Vytáhne JSON objekt z odpovědi modelu (i když ho obalí textem/```)."""
    if not content:
        return {}
    text = content.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[text.find("{"):]
    try:
        return json.loads(text)
    except (json.JSONDecodeError, ValueError):
        pass
    match = _JSON_OBJECT_RE.search(content)
    if match:
        try:
            return json.loads(match.group(0))
        except (json.JSONDecodeError, ValueError):
            return {}
    return {}


def _data_uri(image: bytes, media_type: str = "image/png") -> str:
    encoded = base64.b64encode(image).decode("ascii")
    return f"data:{media_type};base64,{encoded}"


class OpenAICompatProvider:
    """OpenAI-kompatibilní chat endpoint (SGLang / Ollama / vLLM / cloud)."""

    def __init__(self, endpoint: LLMEndpoint):
        self.endpoint = endpoint

    @property
    def supports_vision(self) -> bool:
        return self.endpoint.supports_vision

    def complete_json(
        self, *, system: str, user: str, images: list[bytes] | None = None
    ) -> dict:
        import requests  # líný import – jádro nemusí requests mít, dokud LLM neběží

        ep = self.endpoint
        if images:
            model = ep.vision_model or ep.model
            base_url = ep.vision_url  # vision může běžet na jiném endpointu (Ollama)
            content = [{"type": "text", "text": user}]
            for img in images:
                content.append(
                    {"type": "image_url", "image_url": {"url": _data_uri(img)}}
                )
            user_message = {"role": "user", "content": content}
        else:
            model = ep.model
            base_url = ep.base_url  # text běží na svém endpointu (SGLang)
            user_message = {"role": "user", "content": user}

        payload = {
            "model": model,
            "messages": [{"role": "system", "content": system}, user_message],
            "temperature": 0,
            "response_format": {"type": "json_object"},
        }
        if ep.disable_thinking:
            # Vypnout reasoning u „thinking" modelů (Qwen3 na SGLangu) – jinak
            # extrakce trvá minuty. SGLang/vLLM čtou chat_template_kwargs;
            # doplníme i běžné alternativy, servery neznámé klíče ignorují.
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        headers = {"Content-Type": "application/json"}
        if ep.api_key:
            headers["Authorization"] = f"Bearer {ep.api_key}"

        url = base_url.rstrip("/") + "/chat/completions"
        resp = requests.post(url, json=payload, headers=headers, timeout=ep.timeout)
        resp.raise_for_status()
        data = resp.json()
        content = data["choices"][0]["message"]["content"]
        return parse_model_json(content)

    def probe(self) -> str:
        """Minimální ping endpointu pro ověření připojení. Vrací odpověď modelu."""
        import requests

        ep = self.endpoint
        payload = {
            "model": ep.model,
            "messages": [
                {"role": "system", "content": "Test spojení."},
                {"role": "user", "content": "Odpověz jediným slovem OK."},
            ],
            "temperature": 0,
            "max_tokens": 64,
        }
        headers = {"Content-Type": "application/json"}
        if ep.api_key:
            headers["Authorization"] = f"Bearer {ep.api_key}"
        url = ep.base_url.rstrip("/") + "/chat/completions"
        resp = requests.post(url, json=payload, headers=headers, timeout=ep.timeout)
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"]

    def probe_vision(self) -> str:
        """Ping vision endpointu/modelu (na vlastní URL). Prázdné = bez vision."""
        import requests

        ep = self.endpoint
        if not ep.vision_model:
            return ""
        payload = {
            "model": ep.vision_model,
            "messages": [
                {"role": "system", "content": "Test spojení."},
                {"role": "user", "content": "Odpověz jediným slovem OK."},
            ],
            "temperature": 0,
            "max_tokens": 64,
        }
        headers = {"Content-Type": "application/json"}
        if ep.api_key:
            headers["Authorization"] = f"Bearer {ep.api_key}"
        url = ep.vision_url.rstrip("/") + "/chat/completions"
        resp = requests.post(url, json=payload, headers=headers, timeout=ep.timeout)
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"]


class FallbackProvider:
    """Zkusí poskytovatele po řadě; první úspěch vyhrává.

    Pro vision přeskočí ty, co ho neumí. Když všichni selžou, propadne výjimka
    posledního – pipeline ji zachytí a spadne na heuristiky.
    """

    def __init__(self, providers: list[LLMProvider]):
        self.providers = providers

    @property
    def supports_vision(self) -> bool:
        return any(p.supports_vision for p in self.providers)

    def complete_json(
        self, *, system: str, user: str, images: list[bytes] | None = None
    ) -> dict:
        candidates = self.providers
        if images:
            candidates = [p for p in self.providers if p.supports_vision]
        last_error: Exception | None = None
        for provider in candidates:
            try:
                return provider.complete_json(system=system, user=user, images=images)
            except Exception as exc:  # síť/timeout/parse – zkus dalšího
                last_error = exc
        if last_error:
            raise last_error
        return {}

    @property
    def usage(self) -> dict:
        """Součet tokenů přes poskytovatele, kteří je počítají (Claude)."""
        total: dict = {}
        for provider in self.providers:
            for key, value in (getattr(provider, "usage", None) or {}).items():
                total[key] = total.get(key, 0) + value
        return total

    def probe(self) -> str:
        last_error: Exception | None = None
        for provider in self.providers:
            try:
                return provider.probe()
            except Exception as exc:
                last_error = exc
        if last_error:
            raise last_error
        return ""

    def probe_vision(self) -> str:
        last_error: Exception | None = None
        for provider in self.providers:
            if not getattr(provider, "supports_vision", False):
                continue
            try:
                return provider.probe_vision()
            except Exception as exc:
                last_error = exc
        if last_error:
            raise last_error
        return ""
