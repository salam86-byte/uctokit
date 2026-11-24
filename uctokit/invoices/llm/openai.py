"""Přímé napojení na OpenAI (Chat Completions se schématem výstupu).

Proč ne přes :class:`~.providers.OpenAICompatProvider`: ten je pro vlastní servery
(SGLang, Ollama, vLLM) – posílá ``temperature``, ``json_object`` a
``chat_template_kwargs``, které nové modely OpenAI nechtějí.

``store: false`` – odpovědi se u OpenAI neukládají do historie účtu.
"""

from __future__ import annotations

from .cloud import MAX_TOKENS, CloudError, CloudProvider, encode_image

# 429 znamená buď „zpomal“ (zkusit znovu), nebo „došly peníze“ (nemá smysl).
BILLING_CODES = frozenset({
    "insufficient_quota", "credit_balance_exhausted", "organization_spend_limit_exceeded",
    "project_spend_limit_exceeded", "organization_usage_limit_exceeded",
})


class OpenAIError(CloudError):
    """OpenAI odmítlo nebo nedokončilo dotaz (text je pro člověka, bez klíče)."""


class OpenAIProvider(CloudProvider):
    """OpenAI (``gpt-6-luna``, ``gpt-6.2-sol``…) – text i obrázky, jako Claude."""

    service = "OpenAI"
    example_model = "gpt-6-luna"
    default_url = "https://api.openai.com"
    path = "/v1/chat/completions"
    error = OpenAIError
    retry_status = frozenset({429, 500, 502, 503})
    hints = {
        400: "dotaz nebo název modelu nesedí",
        401: "neplatný API klíč",
        403: "klíč na tenhle model nemá oprávnění",
        404: "model neexistuje – zkontroluj jeho název",
        413: "doklad je pro AI moc velký",
        429: "překročený limit dotazů",
        503: "služba je přetížená – zkus to později",
    }

    def headers(self) -> dict:
        return {"Authorization": f"Bearer {self.endpoint.api_key}", "Content-Type": "application/json"}

    def body(self, model, system, user, images, *, effort, schema) -> dict:
        content = []
        for image in images:
            media_type, data = encode_image(image)
            content.append({"type": "image_url", "image_url": {
                "url": f"data:{media_type};base64,{data}", "detail": "high"}})
        content.append({"type": "text", "text": user})
        body = {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}],
            "max_completion_tokens": MAX_TOKENS,
            "reasoning_effort": effort,
            "store": False,
        }
        if schema is not None:
            body["response_format"] = {"type": "json_schema", "json_schema": {
                "name": "document", "strict": True, "schema": schema}}
        return body

    def read(self, data: dict) -> tuple[str, int, int]:
        usage = data.get("usage") or {}
        message = self._choice(data).get("message") or {}
        return (message.get("content") or "", int(usage.get("prompt_tokens") or 0),
                int(usage.get("completion_tokens") or 0))

    def check(self, data: dict) -> None:
        choice = self._choice(data)
        if (choice.get("message") or {}).get("refusal") or choice.get("finish_reason") == "content_filter":
            raise OpenAIError("OpenAI dokument odmítlo zpracovat (bezpečnostní filtr).")
        if choice.get("finish_reason") == "length":
            raise OpenAIError("OpenAI odpověď nedokončilo (moc dlouhá).")

    @staticmethod
    def _choice(data: dict) -> dict:
        return (data.get("choices") or [{}])[0] or {}

    def can_retry(self, response) -> bool:
        return super().can_retry(response) and not self._no_money(response)

    def hint(self, response) -> str:
        if self._no_money(response):
            return "na účtu OpenAI došel kredit nebo je vyčerpaný strop útraty"
        return super().hint(response)

    def _no_money(self, response) -> bool:
        error = self.error_body(response)
        return response.status_code == 429 and bool(
            BILLING_CODES & {str(error.get("code") or ""), str(error.get("type") or "")})
