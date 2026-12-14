from __future__ import annotations

import asyncio
import sys
import types
from datetime import datetime, timezone

import pytest

from polybot.models import NewsItem
from polybot.news.collector import NewsCollector, _entry_to_news


class _Entry:
    def __init__(self, *, title, link, summary, published_parsed=None, id_=None):
        self.title = title
        self.link = link
        self.summary = summary
        self.published_parsed = published_parsed
        self.id = id_


class _FakeFeed:
    def __init__(self, entries):
        self.entries = entries


def _install_fake_feedparser(monkeypatch, feed_entries: dict[str, list[_Entry]]):
    """Mock global de feedparser. feed_entries: url -> list of Entry."""
    fake = types.SimpleNamespace()

    def parse(url):
        return _FakeFeed(entries=feed_entries.get(url, []))

    fake.parse = parse
    monkeypatch.setitem(sys.modules, "feedparser", fake)


def test_entry_to_news_basic():
    e = _Entry(
        title="Hello",
        link="https://x",
        summary="body",
        published_parsed=(2026, 1, 1, 12, 0, 0, 0, 0, 0),
    )
    n = _entry_to_news(e, source="src")
    assert isinstance(n, NewsItem)
    assert n.title == "Hello"
    assert n.published_at.year == 2026
    assert n.source == "src"


def test_entry_to_news_returns_none_without_title():
    e = _Entry(title=None, link="x", summary="")
    assert _entry_to_news(e, source="src") is None


@pytest.mark.asyncio
async def test_collector_first_pass_seeds_no_handlers(monkeypatch):
    _install_fake_feedparser(monkeypatch, {"f1": [_Entry(title="A", link="https://a", summary="")]})
    collected: list[NewsItem] = []

    async def h(item):
        collected.append(item)

    c = NewsCollector(feeds=["f1"])
    c.on_news(h)
    items = await c.poll_once()
    assert items == []  # primer pass solo siembra
    assert collected == []


@pytest.mark.asyncio
async def test_collector_dispatches_after_first_pass(monkeypatch):
    feeds = {"f1": [_Entry(title="A", link="https://a", summary="", id_="1")]}
    _install_fake_feedparser(monkeypatch, feeds)
    collected: list[NewsItem] = []

    async def h(item):
        collected.append(item)

    c = NewsCollector(feeds=["f1"])
    c.on_news(h)
    await c.poll_once()  # seeds
    # Agregar entry nueva.
    feeds["f1"].append(_Entry(title="B", link="https://b", summary="", id_="2"))
    items = await c.poll_once()
    assert len(items) == 1
    assert items[0].title == "B"
    assert collected and collected[0].title == "B"


@pytest.mark.asyncio
async def test_collector_dedup_by_id(monkeypatch):
    feeds = {"f1": [_Entry(title="A", link="https://a", summary="", id_="1")]}
    _install_fake_feedparser(monkeypatch, feeds)
    c = NewsCollector(feeds=["f1"])
    await c.poll_once()  # seeds id=1
    # Mismo entry con mismo id no se dispara.
    items = await c.poll_once()
    assert items == []


@pytest.mark.asyncio
async def test_collector_handles_parse_exception(monkeypatch):
    fake = types.SimpleNamespace()

    def parse(url):
        raise RuntimeError("network down")

    fake.parse = parse
    monkeypatch.setitem(sys.modules, "feedparser", fake)
    c = NewsCollector(feeds=["f1"])
    items = await c.poll_once()
    assert items == []


@pytest.mark.asyncio
async def test_collector_handler_exception_does_not_kill_loop(monkeypatch):
    feeds = {"f1": [_Entry(title="A", link="https://a", summary="", id_="1")]}
    _install_fake_feedparser(monkeypatch, feeds)

    async def bad_handler(_item):
        raise RuntimeError("oops")

    c = NewsCollector(feeds=["f1"])
    c.on_news(bad_handler)
    await c.poll_once()  # seeds
    feeds["f1"].append(_Entry(title="B", link="https://b", summary="", id_="2"))
    items = await c.poll_once()
    # Aunque el handler explote, el item se reporta.
    assert len(items) == 1


@pytest.mark.asyncio
async def test_collector_no_feeds_does_not_start():
    c = NewsCollector(feeds=[])
    c.start()  # no debe levantar
    await c.stop()
