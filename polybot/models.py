"""Modelos Pydantic v2 — moneda comun entre clients, strategies, execution, db."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class Outcome(str, Enum):
    YES = "YES"
    NO = "NO"


class OrderType(str, Enum):
    GTC = "GTC"  # Good til cancelled
    FOK = "FOK"  # Fill or kill (preferido para arb)
    GTD = "GTD"  # Good til date
    IOC = "IOC"  # Immediate or cancel


class OrderStatus(str, Enum):
    PENDING = "PENDING"
    OPEN = "OPEN"
    PARTIAL = "PARTIAL"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Token(_Frozen):
    """Un outcome (YES o NO) de un mercado."""
    token_id: str
    outcome: Outcome
    price: float | None = None  # ultimo conocido, opcional
    winner: bool | None = None


class Market(_Frozen):
    condition_id: str
    question: str
    end_date: datetime | None = None
    tokens: tuple[Token, ...]
    tick_size: float = 0.01
    neg_risk: bool = False
    liquidity: float = 0.0  # USD
    volume: float = 0.0  # USD lifetime
    closed: bool = False
    active: bool = True

    @field_validator("tokens")
    @classmethod
    def _two_tokens(cls, v: tuple[Token, ...]) -> tuple[Token, ...]:
        if len(v) != 2:
            raise ValueError("Polymarket markets binarios tienen exactamente 2 tokens")
        return v

    def yes_token(self) -> Token:
        for t in self.tokens:
            if t.outcome == Outcome.YES:
                return t
        raise ValueError("market sin token YES")

    def no_token(self) -> Token:
        for t in self.tokens:
            if t.outcome == Outcome.NO:
                return t
        raise ValueError("market sin token NO")

    def token_by_id(self, token_id: str) -> Token:
        for t in self.tokens:
            if t.token_id == token_id:
                return t
        raise ValueError(f"token_id {token_id} no pertenece a este mercado")


class OrderbookLevel(_Frozen):
    price: float
    size: float

    @field_validator("price")
    @classmethod
    def _price_range(cls, v: float) -> float:
        if not (0.0 <= v <= 1.0):
            raise ValueError(f"precio fuera de rango [0,1]: {v}")
        return v

    @field_validator("size")
    @classmethod
    def _size_positive(cls, v: float) -> float:
        if v < 0:
            raise ValueError("size debe ser >= 0")
        return v


class Orderbook(_Frozen):
    token_id: str
    timestamp: datetime
    bids: tuple[OrderbookLevel, ...]  # ordenados desc por price
    asks: tuple[OrderbookLevel, ...]  # ordenados asc por price

    @property
    def best_bid(self) -> OrderbookLevel | None:
        return self.bids[0] if self.bids else None

    @property
    def best_ask(self) -> OrderbookLevel | None:
        return self.asks[0] if self.asks else None

    @property
    def midpoint(self) -> float | None:
        if self.best_bid and self.best_ask:
            return (self.best_bid.price + self.best_ask.price) / 2.0
        return None

    @property
    def spread(self) -> float | None:
        if self.best_bid and self.best_ask:
            return self.best_ask.price - self.best_bid.price
        return None

    def liquidity_within_bps(self, side: Side, bps: int) -> float:
        """USD disponibles en `side` a no mas de `bps` del best price.

        Para BUY consumes asks; para SELL consumes bids.
        """
        if side == Side.BUY:
            if not self.best_ask:
                return 0.0
            limit = self.best_ask.price * (1 + bps / 10_000)
            return sum(lvl.size * lvl.price for lvl in self.asks if lvl.price <= limit)
        else:
            if not self.best_bid:
                return 0.0
            limit = self.best_bid.price * (1 - bps / 10_000)
            return sum(lvl.size * lvl.price for lvl in self.bids if lvl.price >= limit)


class Order(BaseModel):
    """Orden gestionada por nuestro engine.

    No es frozen — el status muta con fills/cancels.
    """
    model_config = ConfigDict(extra="forbid")

    id: str
    client_order_id: str
    token_id: str
    side: Side
    price: float
    size: float  # tamano en shares (NO en USD)
    type: OrderType = OrderType.GTC
    status: OrderStatus = OrderStatus.PENDING
    strategy: str | None = None
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
    filled_size: float = 0.0
    avg_fill_price: float | None = None

    @property
    def remaining_size(self) -> float:
        return max(0.0, self.size - self.filled_size)

    @property
    def notional_usd(self) -> float:
        return self.price * self.size


class Fill(_Frozen):
    order_id: str
    client_order_id: str
    token_id: str
    side: Side
    price: float
    size: float
    fee: float = 0.0
    timestamp: datetime
    paper: bool = False  # True si vino del simulador


class Position(BaseModel):
    """Posicion neta en un token. size > 0 = long YES (o long NO si token NO)."""
    model_config = ConfigDict(extra="forbid")

    token_id: str
    market_condition_id: str
    outcome: Outcome
    size: float = 0.0  # shares
    avg_price: float = 0.0
    realized_pnl: float = 0.0

    def unrealized_pnl(self, mark_price: float) -> float:
        if self.size == 0:
            return 0.0
        return (mark_price - self.avg_price) * self.size

    def notional_usd(self, mark_price: float) -> float:
        return abs(self.size) * mark_price


class Trade(_Frozen):
    """Trade observado en el mercado (ajeno o propio)."""
    token_id: str
    side: Side
    price: float
    size: float
    timestamp: datetime
    taker: str | None = None
    maker: str | None = None


class Signal(_Frozen):
    """Una recomendacion de trade emitida por una estrategia.

    Pasa por risk/limits + sizer antes de convertirse en Order.
    """
    strategy_name: str
    token_id: str
    market_condition_id: str
    side: Side
    target_price: float
    max_size_usd: float = Field(gt=0)
    edge_bps: int  # edge estimado en basis points
    reason: str
    order_type: OrderType = OrderType.GTC
    timestamp: datetime = Field(default_factory=datetime.utcnow)
    metadata: dict[str, Any] = Field(default_factory=dict)


class NewsItem(_Frozen):
    source: str
    title: str
    url: str
    body: str = ""
    published_at: datetime
    fetched_at: datetime = Field(default_factory=datetime.utcnow)


class MetricsSnapshot(_Frozen):
    timestamp: datetime
    equity: float
    exposure: float
    daily_pnl: float
    open_orders: int
    open_positions: int
    realized_pnl_today: float = 0.0
    unrealized_pnl: float = 0.0
