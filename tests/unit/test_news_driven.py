from __future__ import annotations

import pytest

from polybot.models import NewsItem, OrderType, Outcome, Side
from polybot.news.classifier import NewsClassification
from polybot.strategies.news_driven import NewsDrivenStrategy
from polybot.utils.time import utcnow
from tests.fixtures.factories import make_market


class _FakeClassifier:
    def __init__(self, results):
        self.results = results
        self.calls = 0

    async def classify(self, news, markets):  # noqa: ARG002
        self.calls += 1
        return self.results


def _news() -> NewsItem:
    return NewsItem(
        source="x", title="t", url="u", body="b", published_at=utcnow()
    )


@pytest.mark.asyncio
async def test_emits_signal_above_confidence_threshold():
    market = make_market(cid="0xA", yes_id="Y", no_id="N")
    strat = NewsDrivenStrategy(
        classifier=_FakeClassifier(
            [NewsClassification(condition_id="0xA", direction=Outcome.YES, confidence=0.9, reason="x")]
        ),
        markets_provider=lambda: [market],
        confidence_threshold=0.7,
        max_size_usd=5.0,
    )
    sigs = await strat.on_news(_news())
    assert len(sigs) == 1
    s = sigs[0]
    assert s.token_id == "Y"
    assert s.side == Side.BUY
    assert s.order_type == OrderType.IOC
    assert s.metadata["confidence"] == 0.9


@pytest.mark.asyncio
async def test_skips_below_confidence_threshold():
    market = make_market(cid="0xA", yes_id="Y", no_id="N")
    strat = NewsDrivenStrategy(
        classifier=_FakeClassifier(
            [NewsClassification(condition_id="0xA", direction=Outcome.YES, confidence=0.5, reason="x")]
        ),
        markets_provider=lambda: [market],
        confidence_threshold=0.7,
    )
    assert await strat.on_news(_news()) == []


@pytest.mark.asyncio
async def test_skips_unknown_cid():
    market = make_market(cid="0xA", yes_id="Y", no_id="N")
    strat = NewsDrivenStrategy(
        classifier=_FakeClassifier(
            [NewsClassification(condition_id="0xUNKNOWN", direction=Outcome.YES, confidence=0.99, reason="x")]
        ),
        markets_provider=lambda: [market],
    )
    assert await strat.on_news(_news()) == []


@pytest.mark.asyncio
async def test_priced_in_skip_when_price_already_high():
    market = make_market(cid="0xA", yes_id="Y", no_id="N")
    strat = NewsDrivenStrategy(
        classifier=_FakeClassifier(
            [NewsClassification(condition_id="0xA", direction=Outcome.YES, confidence=0.9, reason="x")]
        ),
        markets_provider=lambda: [market],
        market_prices_provider=lambda tid: 0.85,  # ya muy alto
        priced_in_threshold=0.05,
    )
    assert await strat.on_news(_news()) == []


@pytest.mark.asyncio
async def test_no_markets_provider_returns_empty():
    strat = NewsDrivenStrategy(
        classifier=_FakeClassifier([]),
        markets_provider=None,
    )
    assert await strat.on_news(_news()) == []


@pytest.mark.asyncio
async def test_classifier_exception_returns_empty():
    class _Exploding:
        async def classify(self, news, markets):
            raise RuntimeError("boom")

    market = make_market()
    strat = NewsDrivenStrategy(classifier=_Exploding(), markets_provider=lambda: [market])
    assert await strat.on_news(_news()) == []


@pytest.mark.asyncio
async def test_direction_no_uses_no_token():
    market = make_market(cid="0xA", yes_id="Y", no_id="N")
    strat = NewsDrivenStrategy(
        classifier=_FakeClassifier(
            [NewsClassification(condition_id="0xA", direction=Outcome.NO, confidence=0.95, reason="x")]
        ),
        markets_provider=lambda: [market],
    )
    sigs = await strat.on_news(_news())
    assert len(sigs) == 1
    assert sigs[0].token_id == "N"


def test_metadata_keys():
    strat = NewsDrivenStrategy(classifier=_FakeClassifier([]), markets_provider=lambda: [])
    meta = strat.metadata()
    for k in ("name", "edge_hypothesis", "primary_risk", "confidence_threshold"):
        assert k in meta
