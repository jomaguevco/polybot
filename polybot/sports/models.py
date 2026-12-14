"""Modelos plug-in para SportsModelStrategy.

Interface: `ProbModel.predict(market) -> float | None` (probabilidad YES).
None significa "no aplica a este mercado / no tengo opinion".

Modelos incluidos:
- `ConstantProbModel`: util para tests y demos.
- `MappingProbModel`: dict directo condition_id -> probabilidad.
- `EloProbModel`: Elo simple para dos contendientes; requiere registrar el
  mapping condition_id -> (subject_yes, subject_no) y un dict de ratings.

Para tu propio modelo, implementa el Protocol y pasalo a la estrategia.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from polybot.models import Market


class ProbModel(Protocol):
    def predict(self, market: Market) -> float | None: ...


@dataclass(frozen=True)
class ConstantProbModel:
    prob: float

    def predict(self, market: Market) -> float | None:  # noqa: ARG002
        return max(0.0, min(1.0, self.prob))


@dataclass
class MappingProbModel:
    """Mapping directo condition_id -> probabilidad YES."""
    probs: dict[str, float] = field(default_factory=dict)

    def predict(self, market: Market) -> float | None:
        v = self.probs.get(market.condition_id)
        if v is None:
            return None
        return max(0.0, min(1.0, v))


@dataclass
class EloProbModel:
    """Elo clasico binario.

    Para usarlo:
      ratings = {"team_a": 1500, "team_b": 1480}
      mapping = {"<condition_id>": ("team_a", "team_b")}  # YES = team_a gana
      model = EloProbModel(ratings=ratings, mapping=mapping)

    P(YES) = 1 / (1 + 10**((rating_no - rating_yes) / 400))
    """
    ratings: dict[str, float] = field(default_factory=dict)
    mapping: dict[str, tuple[str, str]] = field(default_factory=dict)
    home_advantage: float = 0.0  # bonus en puntos Elo al primero del par

    def predict(self, market: Market) -> float | None:
        pair = self.mapping.get(market.condition_id)
        if pair is None:
            return None
        a, b = pair
        if a not in self.ratings or b not in self.ratings:
            return None
        ra = self.ratings[a] + self.home_advantage
        rb = self.ratings[b]
        return 1.0 / (1.0 + 10 ** ((rb - ra) / 400.0))
