"""PPO self-play on OpenSpiel, with a model-owned pluggable input encoder."""
from __future__ import annotations

import argparse
import json
import random
from collections import Counter
from pathlib import Path

import numpy as np
import torch

from full_train.agents import RandomAgent, RuleAgent
from .encoded_agent import EncodedAgent, EncodedTransition
from .heuristic_prior import HeuristicPrior
from .policy_input import player_observation
from .policy_encoder import POLICY_NETWORKS, context_for, create_model, resolve_factory, resolve_device
from .checkpoint import atomic_json, save_policy, stable_json, metadata
from .ppo import ppo_update
from .game import make_game


def play(game, *, seed, agents, collect=True, expected_roles=None):
    if len(agents) != game.num_players():
        raise ValueError("one agent per seat is required")
    rng = random.Random(seed)
    state = game.new_initial_state()
    transitions = []
    moves = 0
    while not state.is_terminal():
        if moves >= game.max_game_length():
            raise RuntimeError("OpenSpiel max_game_length exceeded")
        if state.is_chance_node():
            ids, probs = zip(*state.chance_outcomes())
            action = rng.choices(ids, weights=probs)[0]
        else:
            seat = state.current_player()
            if expected_roles is not None and tuple(state._assigned_roles) != tuple(expected_roles):
                raise RuntimeError("match role allocation differs from planned deal")
            agent = agents[seat]
            if isinstance(agent, EncodedAgent) or callable(getattr(agent, "decide", None)):
                visible = player_observation(state, seat)
                allowed = list(visible.legal_actions)
                view = visible.view
                role = str(view["role"])
                decision, payload = agent.decide(visible)
            else:  # retain legacy external agents and baselines
                allowed = list(state.legal_actions())
                view = state._env.visible_view(seat)
                role = str(view["role"])
                # Built-in rule/random agents do not need any encoder.
                payload = None if type(agent) in (RandomAgent, RuleAgent) else np.asarray(
                    state.observation_tensor(seat), dtype=np.float32)
                decision = agent.act(payload, allowed, game.codec, view)
            action = int(decision.action)
            if action not in allowed:
                raise ValueError(f"seat={seat}: illegal action {action}")
            if collect:
                transitions.append(EncodedTransition(
                    seat=seat, role=role, obs=payload,
                    legal=tuple(allowed), action=action,
                    old_logp=float(decision.log_prob),
                    old_value=float(decision.value),
                    on_policy=bool(decision.policy_trained),
                    teacher_action=getattr(decision, 'teacher_action', None),
                    action_bias=getattr(decision, 'action_bias', None)))
        state.apply_action(action)
        moves += 1
    if expected_roles is not None and tuple(state._assigned_roles) != tuple(expected_roles):
        raise RuntimeError("match role allocation differs from planned deal")
    returns = state.returns()
    for t in transitions:
        t.reward = float(returns[t.seat])
    return {"winner": state._env.g.winner,
            "truncated": bool(state._env.truncated),
            "rewards": returns,
            "roles": list(state._assigned_roles),
            "transitions": transitions,
            "decision_count": state._env.decision_count,
            "rounds": state._env.g.round}


def train(players=6, iterations=4, games_per_iter=24, seed=42,
          out='results/headless/train', max_rounds=14, lr=3e-4,
          encoder='baseline', encoder_config=None, hidden=128, device='cpu',
          ppo_epochs=3, batch_size=256, max_actions=1500, game=None, network='mlp-v1', prior_strength=0.0):
    if min(iterations, games_per_iter, ppo_epochs, batch_size) <= 0 or lr <= 0:
        raise ValueError("training iteration/batch counts and learning rate must be positive")
    config = {} if encoder_config is None else encoder_config
    if not isinstance(config, dict):
        raise TypeError("encoder_config must be a JSON object")
    # Configuration must be checkpointable. Do not place secrets here.
    config = stable_json(config)
    torch.set_num_threads(1)
    torch.manual_seed(seed)
    np.random.seed(seed)
    rng = random.Random(seed)
    if game is None:
        game = make_game(players, max_rounds=max_rounds, max_actions=max_actions, seed=seed)
    elif game.num_players() != players:
        raise ValueError("players must match supplied game")
    device = resolve_device(device)
    context = context_for(game)
    factory = resolve_factory(encoder)
    policy = create_model(factory, context, config, hidden=hidden, device=device, network=network)
    policy.policy_prior = HeuristicPrior(prior_strength)
    schema = stable_json(policy.encoder.schema())
    old_weights = {k: v.detach().clone() for k, v in policy.named_parameters()}
    optimizer = torch.optim.Adam(policy.parameters(), lr=lr)
    past_policies = []
    metrics = []
    out_path = Path(out)
    out_path.mkdir(parents=True, exist_ok=True)
    if (out_path / "policy_latest.pt").exists():
        raise FileExistsError("output already contains a policy checkpoint; choose a new run directory")
    atomic_json(out_path / "experiment.json", {
        **metadata(game, policy, encoder, config, hidden, 0),
        "seed": seed, "iterations_requested": iterations, "games_per_iter": games_per_iter,
        "learning_rate": lr, "device": str(device),
        "ppo_epochs": ppo_epochs, "batch_size": batch_size,
        "torch_version": str(torch.__version__),
    })

    for it in range(iterations):
        samples = []
        outcomes = Counter()
        samples_by_role = Counter()
        for episode in range(games_per_iter):
            agents = []
            trained_count = 0
            for seat in range(players):
                x = rng.random()
                if x < 0.68:
                    agent = EncodedAgent(policy, training=True)
                    trained_count += 1
                elif x < 0.83:
                    agent = RuleAgent(seed=seed + it*10000 + episode*100 + seat)
                elif past_policies and x < 0.95:
                    agent = EncodedAgent(rng.choice(past_policies), training=False)
                else:
                    agent = RandomAgent(seed=seed + it*10000 + episode*100 + seat)
                agents.append(agent)
            if trained_count == 0:
                agents[0] = EncodedAgent(policy, training=True)
            result = play(game, seed=seed + it*100000 + episode, agents=agents)
            if result['truncated']:
                outcomes['truncated'] += 1
                continue
            outcomes[result['winner']] += 1
            for t in result['transitions']:
                if t.on_policy:
                    samples.append(t)
                    samples_by_role[t.role] += 1
        if not samples:
            raise RuntimeError(f"no completed on-policy samples in iteration {it+1}; outcomes={dict(outcomes)}")
        update = ppo_update(policy, optimizer, samples, epochs=ppo_epochs, batch_size=batch_size)
        if (it+1) % max(1, iterations//3) == 0:
            # Recreate via factory instead of deepcopying an external LLM client.
            # Snapshot opponents retain their own encoder parameters.
            with torch.random.fork_rng(devices=[]):
                past = create_model(factory, context, config, hidden=hidden, device=device, network=network)
            if stable_json(past.encoder.schema()) != schema:
                raise ValueError("factory changed encoder schema")
            existing = [policy, *past_policies]
            existing_params = {id(p) for m in existing for p in m.parameters()}
            if (any(past.encoder is m.encoder for m in existing) or
                    any(id(p) in existing_params for p in past.parameters())):
                raise ValueError("factory must create independent encoder modules and parameters")
            past.load_state_dict(policy.state_dict(), strict=True)
            past.policy_prior = policy.policy_prior
            past.requires_grad_(False)
            past_policies.append(past)
            past_policies = past_policies[-5:]
        row = {"iteration": it+1, "outcomes": dict(outcomes),
               "completed": games_per_iter - outcomes["truncated"], "truncated": outcomes["truncated"],
               "samples_by_role": dict(samples_by_role), **update}
        encoder_metrics = stable_json(policy.encoder.metrics())
        if encoder_metrics:
            row["encoder_counters"] = encoder_metrics
        metrics.append(row)
        print(json.dumps(row, ensure_ascii=False), flush=True)
        save_policy(out_path / "policy_latest.pt", game, policy, encoder, config, hidden, it+1)
        atomic_json(out_path / "training_log.json", metrics)
    changed = {k for k, value in policy.named_parameters()
               if not torch.equal(value, old_weights[k])}
    return {"players": players, "history": metrics, "encoder_schema": schema,
            "weights_changed": bool(changed),
            "encoder_weights_changed": any(k.startswith('encoder.') for k in changed)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--players',type=int,default=6)
    ap.add_argument('--iterations',type=int,default=4)
    ap.add_argument('--games-per-iter',type=int,default=24)
    ap.add_argument('--max-rounds',type=int,default=14)
    ap.add_argument('--seed',type=int,default=42)
    ap.add_argument('--out',default='results/headless/train')
    ap.add_argument('--lr',type=float,default=3e-4)
    ap.add_argument('--encoder', default='baseline',
                    help='built-in Encoder name or trusted module:factory')
    ap.add_argument('--network', choices=POLICY_NETWORKS, default='mlp-v1')
    ap.add_argument('--prior-strength', type=float, default=0.0)
    ap.add_argument('--hidden', type=int, default=128)
    ap.add_argument('--device', default='cpu', help='cpu, auto, cuda, cuda:N')
    ap.add_argument('--ppo-epochs', type=int, default=3)
    ap.add_argument('--batch-size', type=int, default=256)
    ap.add_argument('--max-actions', type=int, default=1500)
    ap.add_argument('--encoder-config', type=json.loads, default={})
    args=ap.parse_args()
    print(json.dumps(train(**vars(args)),ensure_ascii=False,indent=2))


if __name__=='__main__':
    main()
