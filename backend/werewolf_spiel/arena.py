"""Seat-balanced evaluation outside training; accepts different Encoder policies."""
from __future__ import annotations
import argparse
from collections import defaultdict
import json
from pathlib import Path

import torch

from full_train.agents import RandomAgent, RuleAgent
from .checkpoint import load_policy, atomic_json
from .encoded_agent import EncodedAgent
from .train_ppo import play
from .policy_encoder import resolve_device


def evaluate(checkpoint, *, seeds=10, seed=10001, opponent="rule", opponent_checkpoint=None,
             device="cpu", greedy=False, out=None):
    if seeds <= 0:
        raise ValueError("seeds must be positive")
    device = resolve_device(device)
    torch.set_num_threads(1)
    game, policy, policy_meta = load_policy(checkpoint, device=device)
    other = None
    other_meta = None
    if opponent_checkpoint:
        _, other, other_meta = load_policy(opponent_checkpoint, game=game, device=device)
    elif opponent not in {"rule", "random"}:
        raise ValueError("opponent must be rule/random or specify opponent_checkpoint")
    n = game.num_players()
    groups = defaultdict(lambda: {"matches": 0, "wins": 0, "truncated": 0})
    rows = []
    for i in range(seeds):
        # The same chance seed is reused for each controlled seat, giving each
        # seat a turn under the same initial role assignment.
        episode_seed = seed + i * 7919
        for controlled in range(n):
            torch.manual_seed(episode_seed + controlled)
            agents = []
            for seat in range(n):
                if seat == controlled:
                    a = EncodedAgent(policy, training=False, greedy=greedy)
                elif other is not None:
                    a = EncodedAgent(other, training=False, greedy=greedy)
                else:
                    a = (RuleAgent if opponent == "rule" else RandomAgent)(seed=episode_seed + seat)
                agents.append(a)
            result = play(game, seed=episode_seed, agents=agents, collect=False)
            role = result["roles"][controlled]
            team = "wolf" if role == "wolf" else "good"
            truncated = result["truncated"]
            reward = result["rewards"][controlled]
            for key in ("overall", f"team:{team}", f"role:{role}"):
                if truncated:
                    groups[key]["truncated"] += 1
                else:
                    groups[key]["matches"] += 1
                    groups[key]["wins"] += int(reward > 0)
            rows.append({"seed": episode_seed, "controlled_seat": controlled, "role": role,
                         "team": team, "winner": result["winner"], "reward": reward,
                         "truncated": truncated, "rounds": result["rounds"]})
    summaries = {}
    for key, vals in groups.items():
        summaries[key] = {**vals, "win_rate": vals["wins"] / vals["matches"] if vals["matches"] else None}
    report = {
        "checkpoint": str(checkpoint),
        "encoder_schema": policy_meta["encoder_schema"],
        "opponent": str(opponent_checkpoint) if opponent_checkpoint else opponent,
        "opponent_encoder_schema": other_meta["encoder_schema"] if other_meta else None,
        "players": n, "seeds": seeds, "first_seed": seed, "greedy": greedy,
        "total_games": len(rows), "summary": summaries, "games": rows,
    }
    if out:
        path = Path(out)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(path, report)
    return report


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--checkpoint", required=True)
    ap.add_argument("--seeds", type=int, default=10, help="each seed plays once per controlled seat")
    ap.add_argument("--seed", type=int, default=10001)
    ap.add_argument("--opponent", choices=["rule", "random"], default="rule")
    ap.add_argument("--opponent-checkpoint", help="another compatible policy, with any Encoder")
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--greedy", action="store_true")
    ap.add_argument("--out")
    args = ap.parse_args()
    result = evaluate(**vars(args))
    print(json.dumps({k: v for k, v in result.items() if k != "games"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
