"""Trusted orchestration: deal roles, then create a version lineup.

Agents receive player-visible data only through the existing play loop.
Role assignment is replayed by real explicit chance, not injected into Game.
"""
from __future__ import annotations
import hashlib
import random

from werewolf_spiel.game import make_game
from werewolf_spiel.train_ppo import play
from .engine import RoleEngine


def seed_for(seed, *parts):
    text = "|".join(str(x) for x in (seed, *parts)).encode()
    return int.from_bytes(hashlib.sha256(text).digest()[:8], "big") % (2**63-1)


def deal_roles(game, seed):
    rng = random.Random(seed)
    state = game.new_initial_state()
    for _ in range(game.num_players()):
        ids, probs = zip(*state.chance_outcomes())
        state.apply_action(rng.choices(ids, weights=probs)[0])
    return tuple(state._assigned_roles)


def target_seats(roles, role, rng, scope):
    seats = tuple(i for i, r in enumerate(roles) if r == role)
    if not seats:
        raise ValueError(f"role {role} is absent")
    if scope == "all":
        return seats
    if scope == "single":
        return (rng.choice(seats),)
    raise ValueError("scope must be single or all")


def baseline_engine(role, kind):
    return RoleEngine({"role": role, "kind": kind, "id": f"{role}:{kind}",
                       "decoder": "inline-v1"})


def lineup_for(roles, snapshot, loader, rng, context):
    lineup = []
    for role in roles:
        champion = snapshot["champions"][role]
        history = snapshot["history"][role]
        if context in {"rule", "random"}:
            engine = baseline_engine(role, context)
        elif context == "champions":
            engine = loader.load(champion)
        elif context == "history":
            engine = loader.load(rng.choice(history or [champion]))
        elif context == "mixed":
            x = rng.random()
            if x < .60:
                engine = loader.load(champion)
            elif x < .85:
                engine = loader.load(rng.choice(history or [champion]))
            else:
                engine = baseline_engine(role, rng.choice(("rule", "random")))
        else:
            raise ValueError("unknown matchmaking context")
        lineup.append(engine)
    return lineup


def run_match(game, *, seed, roles, lineup, trained=(), collect=False, greedy=False):
    if len(lineup) != game.num_players() or any(
            engine.spec["role"] != role for engine, role in zip(lineup, roles)):
        raise ValueError("each engine must match the dealt seat role")
    if len(roles) != game.num_players():
        raise ValueError("invalid role assignment")
    # Each game owns a fixed per-seat deterministic decoder configuration.
    # OpenSpiel clone/replay recreates the same configuration and actions.
    match_game = make_game(game.num_players(), max_rounds=game.max_rounds,
        max_actions=game.max_actions, seed=game.seed, board=game.board,
        rules=game.rules, extra_commands=game.extra_commands,
        stage_handlers=game.stage_handlers,
        speech_decoders=tuple(e.decoder for e in lineup))
    trained = set(trained)
    agents = [e.bind(seed_for(seed, "agent", seat), training=seat in trained, greedy=greedy)
              for seat, e in enumerate(lineup)]
    result = play(match_game, seed=seed, agents=agents, collect=collect,
                  expected_roles=roles)
    if any(t.on_policy != (t.seat in trained) for t in result["transitions"]):
        raise RuntimeError("off-policy trajectory was marked trainable")
    return result
