"""LLM extrakce faktur – pluggable endpoint (lokální SGLang/Ollama, cloud záloha).

Jádro nezná konkrétního poskytovatele: pracuje přes :class:`LLMProvider`
(Protocol). Konkrétní klienti: OpenAI-kompatibilní v :mod:`.providers`, přímé
Claude API v :mod:`.claude` (``LLMEndpoint(api="claude")``).
"""

from .base import (
    LLMConfig,
    LLMEndpoint,
    LLMInvoiceExtractor,
    LLMProvider,
    build_provider,
)

__all__ = [
    "LLMConfig",
    "LLMEndpoint",
    "LLMInvoiceExtractor",
    "LLMProvider",
    "build_provider",
]
