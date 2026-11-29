"""Run random and small learned-policy games through pyspiel.State only."""
from __future__ import annotations
import argparse
import json
import random
from collections import Counter

import pyspiel
from .game import make_game


def sample_game(game, seed: int):
    state = game.new_initial_state()
    rng = random.Random(seed)
    count = 0
    while not state.is_terminal():
        if count >= game.max_game_length():
            raise RuntimeError(f"state failed to terminate: {state}")
        if state.is_chance_node():
            xs = state.chance_outcomes()
            actions, weights = zip(*xs)
            a = rng.choices(actions, weights=weights, k=1)[0]
        else:
            a = rng.choice(state.legal_actions())
        state.apply_action(a)
        count += 1
    return {"returns": state.returns(),
            "winner": state._env.g.winner,
            "truncated": state._env.truncated,
            "round": state._env.g.round,
            "decisions": state._env.decision_count,
            "moves": count,
            "roles": Counter(state._assigned_roles)}


def run(players=6, episodes=5, max_rounds=14, seed=0):
    game = make_game(players, max_rounds=max_rounds, seed=seed)
    rows = [sample_game(game, seed+i*7919) for i in range(episodes)]
    return {"players": players, "episodes": episodes,
            "winners": dict(Counter(r["winner"] or "truncated" for r in rows)),
            "truncated": sum(r["truncated"] for r in rows),
            "avg_round": sum(r["round"] for r in rows)/episodes,
            "avg_moves": sum(r["moves"] for r in rows)/episodes,
            "example_roles": dict(rows[0]["roles"])}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--players',type=int,default=6)
    ap.add_argument('--episodes',type=int,default=5)
    ap.add_argument('--max-rounds',type=int,default=14)
    ap.add_argument('--seed',type=int,default=0)
    args=ap.parse_args()
    print(json.dumps(run(args.players,args.episodes,args.max_rounds,args.seed),
                     indent=2,ensure_ascii=False))

if __name__ == '__main__':main()
