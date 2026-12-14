from __future__ import annotations

import json

import pytest

from polybot.models import NewsItem, Outcome
from polybot.news.classifier import (
    AnthropicNewsClassifier,
    NewsClassification,
    build_prompt,
    parse_response_json,
)
from polybot.utils.time import utcnow
from tests.fixtures.factories import make_market


def _news() -> NewsItem:
    return NewsItem(
        source="reuters",
        title="Big company X announces merger",
        url="https://r/abc",
        body="Body...",
        published_at=utcnow(),
    )


def test_build_prompt_lists_markets():
    m1 = make_market(cid="0xA")
    m2 = make_market(cid="0xB")
    prompt = build_prompt(_news(), [m1, m2])
    assert "0xA" in prompt
    assert "0xB" in prompt
    assert "Big company X" in prompt


def test_parse_response_basic_array():
    raw = json.dumps([
        {"condition_id": "0xA", "direction": "YES", "confidence": 0.85, "reason": "x"},
        {"condition_id": "0xB", "direction": "NO", "confidence": 0.6, "reason": "y"},
    ])
    out = parse_response_json(raw)
    assert len(out) == 2
    assert out[0].direction == Outcome.YES
    assert out[1].direction == Outcome.NO


def test_parse_response_strips_markdown_fences():
    raw = "```json\n[{\"condition_id\": \"0xA\", \"direction\": \"YES\", \"confidence\": 0.9, \"reason\": \"x\"}]\n```"
    out = parse_response_json(raw)
    assert len(out) == 1
    assert out[0].confidence == 0.9


def test_parse_response_invalid_json_returns_empty():
    assert parse_response_json("not json at all") == []


def test_parse_response_skips_invalid_items():
    raw = json.dumps([
        {"condition_id": "", "direction": "YES", "confidence": 0.9, "reason": ""},  # cid vacio
        {"condition_id": "0xA", "direction": "MAYBE", "confidence": 0.9, "reason": ""},  # dir invalida
        {"condition_id": "0xB", "direction": "YES", "confidence": 1.5, "reason": ""},  # conf > 1
        {"condition_id": "0xC", "direction": "YES", "confidence": 0.8, "reason": "ok"},  # OK
    ])
    out = parse_response_json(raw)
    assert len(out) == 1
    assert out[0].condition_id == "0xC"


def test_parse_response_not_a_list_returns_empty():
    assert parse_response_json('{"foo": "bar"}') == []


def test_anthropic_requires_api_key():
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        AnthropicNewsClassifier(api_key="")


@pytest.mark.asyncio
async def test_anthropic_classifier_with_fake_client():
    """Inyeccion del cliente fake — no toca el SDK real."""

    class _FakeBlock:
        def __init__(self, text):
            self.text = text

    class _FakeResp:
        def __init__(self, text):
            self.content = [_FakeBlock(text)]

    class _FakeMessages:
        def create(self, **_kwargs):
            return _FakeResp(
                json.dumps(
                    [
                        {
                            "condition_id": "0xZ",
                            "direction": "YES",
                            "confidence": 0.9,
                            "reason": "fake",
                        }
                    ]
                )
            )

    class _FakeClient:
        messages = _FakeMessages()

    clf = AnthropicNewsClassifier(api_key="fake", client=_FakeClient())
    out = await clf.classify(_news(), [make_market(cid="0xZ")])
    assert len(out) == 1
    assert out[0].condition_id == "0xZ"


@pytest.mark.asyncio
async def test_anthropic_classifier_returns_empty_on_sdk_error():
    class _RaisingMessages:
        def create(self, **_kwargs):
            raise RuntimeError("rate limited")

    class _Client:
        messages = _RaisingMessages()

    clf = AnthropicNewsClassifier(api_key="fake", client=_Client())
    out = await clf.classify(_news(), [make_market()])
    assert out == []
