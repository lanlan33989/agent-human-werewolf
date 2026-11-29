"""Native headless multi-role werewolf training over the existing engine.Game.

This package never changes original game rules; it schedules Game's public
methods and intentionally leaves pyspiel optional.
"""
from .env import FullWerewolfEnv
from .agents import RandomAgent, RuleAgent, NetworkAgent

__all__ = ['FullWerewolfEnv','FullGameIR','RandomAgent','RuleAgent','NetworkAgent']


def __getattr__(name):
    # Legacy native/GameIR consumers can still opt in; the OpenSpiel route
    # never imports the old IR implementation by default.
    if name == "FullGameIR":
        from .ir import FullGameIR
        return FullGameIR
    raise AttributeError(name)
