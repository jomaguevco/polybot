"""News classifier — interface + implementacion con Claude.

El classifier recibe (NewsItem, candidate_markets) y retorna una lista de
clasificaciones [{condition_id, direction, confidence, reason}].

Para tests: implementar `Protocol` con un fake. Para produccion: usar
`AnthropicNewsClassifier` (requiere `pip install anthropic` + ANTHROPIC_API_KEY).
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Protocol

from polybot.models import Market, NewsItem, Outcome
from polybot.observability.logger import get_logger

log = get_logger(__name__)


@dataclass(frozen=True)
class NewsClassification:
    condition_id: str
    direction: Outcome  # YES o NO
    confidence: float  # [0, 1]
    reason: str


class NewsClassifier(Protocol):
    async def classify(
        self, news: NewsItem, markets: list[Market]
    ) -> list[NewsClassification]: ...


# Modelo Claude por defecto: haiku 4.5 — rapido y barato para clasificar noticias.
_DEFAULT_CLAUDE_MODEL = "claude-haiku-4-5-20251001"


_PROMPT_TEMPLATE = """\
Eres un analista de mercados de prediccion. Te paso una noticia y una lista de mercados activos en Polymarket.
Tu tarea: identificar cuales mercados deberian moverse por esta noticia y en que direccion (YES o NO).

NOTICIA:
Source: {source}
Title: {title}
Body: {body}
Published: {published_at}

MERCADOS ACTIVOS:
{markets_block}

Responde EXCLUSIVAMENTE con JSON valido (array). Cada elemento:
{{"condition_id": "...", "direction": "YES"|"NO", "confidence": 0.0-1.0, "reason": "una linea"}}

Reglas:
- Si la noticia no afecta claramente a ningun mercado, responde [].
- confidence < 0.6 si la noticia es ambigua o no clara.
- direction debe ser exactamente "YES" o "NO".
- No inventes condition_ids: usa solo los listados arriba.
- No incluyas markdown ni texto explicativo, solo el array JSON.
"""


def build_prompt(news: NewsItem, markets: list[Market]) -> str:
    markets_block = "\n".join(
        f"- {m.condition_id}: {m.question}" for m in markets
    )
    return _PROMPT_TEMPLATE.format(
        source=news.source,
        title=news.title,
        body=news.body[:1500],  # cap para no inflar prompt
        published_at=news.published_at.isoformat(),
        markets_block=markets_block or "(ninguno)",
    )


def parse_response_json(raw: str) -> list[NewsClassification]:
    """Parsea la respuesta del LLM. Tolera fences ```json ... ```. Defensivo."""
    text = raw.strip()
    if text.startswith("```"):
        # remueve la primera y la ultima fence
        lines = text.splitlines()
        if lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        log.warning("news.parse_response.invalid_json", error=str(e))
        return []
    if not isinstance(data, list):
        log.warning("news.parse_response.not_list", type=type(data).__name__)
        return []
    out: list[NewsClassification] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        cid = str(item.get("condition_id") or "").strip()
        dir_raw = str(item.get("direction") or "").strip().upper()
        try:
            conf = float(item.get("confidence", 0))
        except (TypeError, ValueError):
            continue
        if not cid or dir_raw not in ("YES", "NO") or not (0.0 <= conf <= 1.0):
            continue
        out.append(
            NewsClassification(
                condition_id=cid,
                direction=Outcome(dir_raw),
                confidence=conf,
                reason=str(item.get("reason") or ""),
            )
        )
    return out


class AnthropicNewsClassifier:
    """Wrapper sobre el SDK de Anthropic (claude.ai).

    Carga el SDK de forma diferida — no se necesita anthropic instalado para
    importar este modulo. La instanciacion sin API key levanta error claro.
    """

    def __init__(
        self,
        *,
        api_key: str,
        model: str = _DEFAULT_CLAUDE_MODEL,
        max_tokens: int = 512,
        client: Any | None = None,
    ) -> None:
        if not api_key:
            raise RuntimeError("AnthropicNewsClassifier requiere ANTHROPIC_API_KEY")
        self.model = model
        self.max_tokens = max_tokens
        if client is not None:
            self._client = client
        else:
            try:
                from anthropic import Anthropic
            except ImportError as e:
                raise RuntimeError(
                    "Falta instalar `anthropic` (pip install anthropic)"
                ) from e
            self._client = Anthropic(api_key=api_key)

    async def classify(
        self, news: NewsItem, markets: list[Market]
    ) -> list[NewsClassification]:
        prompt = build_prompt(news, markets)
        # SDK Anthropic es sync; lo lanzamos en thread.
        import asyncio

        def _call() -> str:
            resp = self._client.messages.create(
                model=self.model,
                max_tokens=self.max_tokens,
                messages=[{"role": "user", "content": prompt}],
            )
            # resp.content es lista de bloques; nos quedamos con el primer text.
            for block in getattr(resp, "content", []):
                text = getattr(block, "text", None)
                if text:
                    return text
            return ""

        try:
            raw = await asyncio.to_thread(_call)
        except Exception as e:  # noqa: BLE001
            log.warning("news.anthropic.call_failed", error=str(e))
            return []
        return parse_response_json(raw)
