"""One source-game declaration; this imports existing research bridge, not rules."""
from spiel_mvp.bridge import Werewolf4Bridge
from spiel_mvp.actions import ActionCodec
from .ir import GameSpec, compile_game

SPEC = GameSpec(
    name="werewolf_symbolic4_ir_mvp",
    ruleset="smoke_4_1wolf_3villager",
    players=4,
    num_actions=ActionCodec(4).size,
    obs_size=94,
    max_rounds=5,
    phases=("night", "dawn", "discuss", "vote", "exile", "ended"),
    action_kinds=("kill", "accuse", "defend", "speak_pass", "vote", "abstain"),
)


def build_ir():
    return compile_game(SPEC, Werewolf4Bridge)
