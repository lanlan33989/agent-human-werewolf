"""Game -> declarative GameIR -> native / OpenSpiel adapters, research smoke only."""
from .ir import GameSpec, GameIR, compile_game

__all__ = ["GameSpec", "GameIR", "compile_game"]
