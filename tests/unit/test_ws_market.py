from __future__ import annotations

import pytest

from polybot.clients.ws_market import (
    apply_price_change,
    market_subscribe_message,
    parse_book_message,
    parse_last_trade_price,
)
from polybot.models import Side
from tests.fixtures.factories import make_book


def test_parse_book_basic():
    msg = {
        "event_type": "book",
        "asset_id": "tok-1",
        "buys": [{"price": "0.49", "size": "100"}, {"price": "0.48", "size": "50"}],
        "sells": [{"price": "0.51", "size": "100"}],
        "timestamp": "1700000000000",
    }
    book = parse_book_message(msg)
    assert book is not None
    assert book.token_id == "tok-1"
    # bids descendentes, asks ascendentes
    assert [lvl.price for lvl in book.bids] == [0.49, 0.48]
    assert [lvl.price for lvl in book.asks] == [0.51]


def test_parse_book_returns_none_for_other_events():
    assert parse_book_message({"event_type": "trade"}) is None
    assert parse_book_message({}) is None


def test_parse_book_skips_invalid_levels():
    msg = {
        "event_type": "book",
        "asset_id": "tok-1",
        "buys": [
            {"price": "1.5", "size": "100"},      # fuera de rango
            {"price": "abc", "size": "100"},       # no parsea
            {"price": "0.49", "size": "100"},      # OK
            {"price": "0.40", "size": "-5"},       # size negativo
        ],
        "sells": [],
    }
    book = parse_book_message(msg)
    assert book is not None
    assert len(book.bids) == 1


def test_apply_price_change_updates_existing_levels():
    book = make_book(
        token_id="tok-1",
        bids=[(0.49, 100.0)],
        asks=[(0.51, 100.0)],
    )
    msg = {
        "event_type": "price_change",
        "asset_id": "tok-1",
        "changes": [
            {"price": "0.49", "side": "BUY", "size": "200"},
            {"price": "0.51", "side": "SELL", "size": "0"},  # elimina nivel
            {"price": "0.50", "side": "SELL", "size": "300"},  # nuevo nivel
        ],
        "timestamp": "1700000001000",
    }
    new_book = apply_price_change(book, msg)
    assert new_book is not None
    assert dict((lvl.price, lvl.size) for lvl in new_book.bids) == {0.49: 200.0}
    assert dict((lvl.price, lvl.size) for lvl in new_book.asks) == {0.50: 300.0}


def test_apply_price_change_returns_none_for_wrong_token():
    book = make_book(token_id="tok-1")
    msg = {
        "event_type": "price_change",
        "asset_id": "tok-other",
        "changes": [],
    }
    assert apply_price_change(book, msg) is None


def test_apply_price_change_returns_none_for_other_event():
    book = make_book(token_id="tok-1")
    assert apply_price_change(book, {"event_type": "book"}) is None


def test_parse_last_trade_price_basic():
    msg = {
        "event_type": "last_trade_price",
        "asset_id": "tok-1",
        "price": "0.42",
        "size": "10",
        "side": "SELL",
        "timestamp": "2026-01-01T12:00:00Z",
    }
    t = parse_last_trade_price(msg)
    assert t is not None
    assert t.side == Side.SELL
    assert t.price == 0.42
    assert t.token_id == "tok-1"


def test_parse_last_trade_price_returns_none_invalid():
    assert parse_last_trade_price({"event_type": "book"}) is None
    assert parse_last_trade_price({"event_type": "last_trade_price"}) is None


def test_market_subscribe_message():
    msg = market_subscribe_message(["tok-1", "tok-2"])
    assert msg["type"] == "MARKET"
    assert msg["assets_ids"] == ["tok-1", "tok-2"]
