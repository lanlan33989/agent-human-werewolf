"""Minimal REAL policy-gradient training, usable with OpenSpiel or native Game bridge.

Usage from original repository's backend directory:
    python -m spiel_mvp.train_reinforce --source native --episodes 300
    python -m spiel_mvp.train_reinforce --source openspiel --episodes 300

Identical game/action observations. REINFORCE is an intentionally tiny baseline,
NOT competitive multiagent learning (later: recurrent PPO / PSRO / belief search).
"""
from __future__ import annotations
import argparse
import random
from collections import defaultdict
from pathlib import Path

import numpy as np
import torch
from torch import nn
from torch.distributions import Categorical
from .actions import ActionCodec
from .bridge import Werewolf4Bridge

OBS_SIZE = 94
N_ACTIONS = ActionCodec(4).size


def policy_net():
    return nn.Sequential(nn.Linear(OBS_SIZE, 64), nn.Tanh(),
                         nn.Linear(64, 64), nn.Tanh(),
                         nn.Linear(64, N_ACTIONS))


def play_native(rng: random.Random, net, training=True, controlled=None):
    b = Werewolf4Bridge(wolf_seat=rng.randrange(4), max_rounds=5)
    trace = []
    steps = 0
    while not b.is_terminal():
        steps += 1
        if steps > 250:
            raise RuntimeError("game loop too long")
        seat = b.current_actor()
        allowed = b.legal_actions(seat)
        if controlled is not None and seat != controlled:
            action = rng.choice(allowed)
        else:
            obs = torch.tensor(b.observation(seat), dtype=torch.float32)
            logits = net(obs)
            mask = torch.full((N_ACTIONS,), -1e9)
            mask[allowed] = 0.
            dist = Categorical(logits=logits + mask)
            action = int(dist.sample() if training else torch.argmax(logits + mask))
            if training:
                trace.append((seat, dist.log_prob(torch.tensor(action)), dist.entropy()))
        b.apply(seat, action)
    return trace, b.returns(), b.g.winner, b.g.players[0].role.value


def play_openspiel(rng: random.Random, net, training=True, controlled=None):
    import pyspiel
    from . import openspiel_game  # noqa: F401 - registration side effect
    game = pyspiel.load_game("werewolf_symbolic4_mvp")
    s = game.new_initial_state()
    trace = []
    steps = 0
    while not s.is_terminal():
        steps += 1
        if steps > 250:
            raise RuntimeError("OpenSpiel game loop too long")
        if s.is_chance_node():
            actions, probs = zip(*s.chance_outcomes())
            s.apply_action(rng.choices(actions, probs)[0])
            continue
        seat = s.current_player()
        allowed = s.legal_actions(seat)
        if controlled is not None and seat != controlled:
            action = rng.choice(allowed)
        else:
            # GameType deliberately provides observation tensor rather than a
            # lossy, incorrectly labelled perfect-recall information tensor.
            obs = torch.tensor(s.observation_tensor(seat), dtype=torch.float32)
            logits = net(obs)
            mask = torch.full((N_ACTIONS,), -1e9)
            mask[allowed] = 0.
            dist = Categorical(logits=logits + mask)
            action = int(dist.sample() if training else torch.argmax(logits + mask))
            if training:
                trace.append((seat, dist.log_prob(torch.tensor(action)), dist.entropy()))
        s.apply_action(action)
    return trace, s.returns(), s.bridge.g.winner, s.bridge.g.players[0].role.value


def evaluate(net, source, seed, games):
    rng = random.Random(seed)
    wins = defaultdict(list)
    for _ in range(games):
        _, returns, _, role = source(rng, net, training=False, controlled=0)
        if returns[0] != 0:
            wins[role].append(float(returns[0] > 0))
    return {key: {"games": len(value), "win_rate": round(float(np.mean(value)), 4)}
            for key, value in wins.items() if value}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", choices=("native", "openspiel"), default="native")
    ap.add_argument("--episodes", type=int, default=300)
    ap.add_argument("--eval", type=int, default=100)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--out", default="vote_policy_smoke.pt")
    args = ap.parse_args()
    torch.manual_seed(args.seed)
    rng = random.Random(args.seed)
    source = play_native if args.source == "native" else play_openspiel
    net = policy_net()
    optim = torch.optim.Adam(net.parameters(), lr=3e-4)
    rolling = defaultdict(float)
    for ep in range(1, args.episodes + 1):
        trace, returns, _, _ = source(rng, net, training=True)
        if trace:
            terms = []
            for seat, logp, entropy in trace:
                target = float(returns[seat])
                advantage = target - rolling[seat]
                terms.append(-advantage * logp - 0.003 * entropy)
            loss = torch.stack(terms).mean()
            optim.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(net.parameters(), 1.0)
            optim.step()
            for seat in range(4):
                rolling[seat] = 0.95 * rolling[seat] + 0.05 * float(returns[seat])
        if ep % max(1, args.episodes // 5) == 0:
            print(f"episode {ep}/{args.episodes} returns={returns}")
    result = evaluate(net, source, seed=args.seed + 100_001, games=args.eval)
    print("held-out vs random seats:", result)
    torch.save({"weights": net.state_dict(), "source": args.source,
                "obs_size": OBS_SIZE, "n_actions": N_ACTIONS,
                "role_balanced_eval": result}, args.out)
    print("checkpoint:", Path(args.out).resolve())


if __name__ == "__main__":
    main()
