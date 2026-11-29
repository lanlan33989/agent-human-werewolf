"""A small multi-game registry. More games provide GameAdapter factories."""
from dataclasses import dataclass
from typing import Callable
from .protocol import GameAdapter


@dataclass(frozen=True)
class GameConfig:
    game_id: str
    ruleset: str
    max_rounds: int = 5
    schema_version: int = 1


class GameRegistry:
    def __init__(self):
        self._factories: dict[str, Callable[..., GameAdapter]] = {}

    def register(self, name: str, factory: Callable[..., GameAdapter]) -> None:
        if name in self._factories:
            raise ValueError(f"already registered: {name}")
        self._factories[name] = factory

    def create(self, name: str, **kwargs) -> GameAdapter:
        if name not in self._factories:
            raise KeyError(name)
        return self._factories[name](**kwargs)


def default_registry() -> GameRegistry:
    from .bridge import Werewolf4Bridge
    out = GameRegistry()
    out.register("werewolf_symbolic4_mvp", Werewolf4Bridge)
    return out
