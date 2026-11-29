"""Train one-seat REINFORCE vs random opponents on GAMEIR, show before/after.

Use the REAL backend/engine.py when available; tests/stub_engine is TEST ONLY.
No pyspiel required for native training; optional pyspiel smoke is separate.
"""
from __future__ import annotations
import argparse
import json
import random
from collections import defaultdict
from pathlib import Path
import numpy as np
import torch
from torch import nn
from torch.distributions import Categorical
from spiel_mvp.train_reinforce import policy_net
from .werewolf import build_ir, SPEC


def play(ir, net, rng, train=False, wolf_seat=None):
    seat = rng.randrange(SPEC.players) if wolf_seat is None else wolf_seat
    state = ir.new_state(wolf_seat=seat, seed=0)
    trace = []
    count = 0
    while not state.is_terminal():
        count += 1
        if count > 250:
            raise RuntimeError("possibly non-terminating game")
        actor = state.current_player()
        allowed = state.legal_actions(actor)
        if actor != 0:
            action = rng.choice(allowed)
        else:
            obs = torch.tensor(state.observation(0), dtype=torch.float32)
            logits = net(obs)
            mask = torch.full((SPEC.num_actions,), -1e9)
            mask[allowed] = 0.0
            dist = Categorical(logits=logits + mask)
            selected = dist.sample() if train else torch.argmax(logits + mask)
            action = int(selected)
            if train:
                trace.append((dist.log_prob(selected), dist.entropy()))
        state.apply_action(action)
    return trace, float(state.returns()[0]), state._game.g.players[0].role.value, count


def evaluate(ir, net, n_games, seed):
    buckets = defaultdict(list)
    lengths = []
    with torch.no_grad():
        for game_idx in range(n_games):
            # Same role allocation and per-game random-opponent seed before/after.
            game_rng = random.Random(seed + game_idx * 7919)
            wolf_seat = game_idx % SPEC.players
            _, value, role, length = play(
                ir, net, game_rng, train=False, wolf_seat=wolf_seat)
            if value != 0:  # draws / timeouts are not counted as wins
                buckets[role].append(int(value > 0))
            lengths.append(length)
    return {"samples": n_games,
            "mean_actions": round(float(np.mean(lengths)), 2),
            "by_role": {r: {"n": len(v), "wins": sum(v),
                            "win_rate": round(float(np.mean(v)), 4)}
                        for r, v in sorted(buckets.items())}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--episodes", type=int, default=200)
    ap.add_argument("--eval-games", type=int, default=200)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--output", default="gameir_smoke_result.json")
    ap.add_argument("--checkpoint", default="gameir_smoke_policy.pt")
    ap.add_argument("--engine-source", choices=("real", "test_stub"), default="real")
    args = ap.parse_args()
    torch.manual_seed(args.seed)
    torch.set_num_threads(1)
    ir = build_ir()
    net = policy_net()
    before = evaluate(ir, net, args.eval_games, seed=args.seed + 1000)
    rng = random.Random(args.seed)
    opt = torch.optim.Adam(net.parameters(), lr=0.001)
    baseline = 0.
    loss_track = []
    ep_returns = []
    for ep in range(args.episodes):
        trace, ret, _, _ = play(ir, net, rng, train=True)
        if trace:
            loss = torch.stack([-(ret - baseline) * lp - 0.003 * entropy
                                for lp, entropy in trace]).mean()
            opt.zero_grad()
            loss.backward()
            nn.utils.clip_grad_norm_(net.parameters(), max_norm=1.)
            opt.step()
            loss_track.append(float(loss.detach()))
        baseline = 0.98 * baseline + 0.02 * ret
        ep_returns.append(ret)
    after = evaluate(ir, net, args.eval_games, seed=args.seed + 1000)
    result = {
        "experiment": "GameIR smoke: one controlled seat vs 3 random agents",
        "engine_source": args.engine_source,
        "ruleset": SPEC.ruleset,
        "seed": args.seed,
        "episodes": args.episodes,
        "evaluate_games": args.eval_games,
        "baseline": before,
        "trained": after,
        "train_mean_return": float(np.mean(ep_returns)),
        "train_loss_last_20_mean": float(np.mean(loss_track[-20:])),
        "limitations": [
            "four-seat smoke rules, not full production werewolf rules",
            "balanced controlled-seat roles with common opponent seeds, not a full paired-action statistical test",
            "400 episodes do not demonstrate stable policy improvement or human-level skill",
            "requires real engine for production verification; test_stub is a substitute",
            "the OpenSpiel adapter requires pyspiel and is unverified when unavailable",
        ],
    }
    Path(args.output).write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    torch.save({"weights": net.state_dict(), "game_spec": SPEC.__dict__,
                "experiment": result["experiment"]}, args.checkpoint)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
