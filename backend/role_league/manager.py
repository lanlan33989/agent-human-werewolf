"""Train candidates, freeze snapshots, play paired games, promote by evidence."""
from __future__ import annotations
from collections import Counter
from pathlib import Path
import math
import random
from time import perf_counter
import uuid

import numpy as np
import torch

from full_train.speech import decoder_supported
from werewolf_spiel.checkpoint import atomic_json, load_policy, save_policy, stable_json
from werewolf_spiel.heuristic_prior import HeuristicPrior
from werewolf_spiel.policy_encoder import (
    context_for, create_model, resolve_device, resolve_factory,
)
from werewolf_spiel.ppo import ppo_update
from .engine import EngineLoader, RoleEngine
from .matchmaking import deal_roles, lineup_for, run_match, seed_for, target_seats
from .registry import EngineRegistry, check_encoder, check_decoder

CONTEXTS = ("champions", "history", "rule", "random")


def run_dir(registry, section, role):
    path = registry.root / section / f"{role}-{uuid.uuid4().hex[:12]}"
    path.mkdir(parents=True, exist_ok=False)
    return path


def train_candidate(registry, role, *, encoder="baseline", encoder_config=None,
                    decoder="inline-v1", network="mlp-v1", hidden=128, iterations=4, games_per_iter=24,
                    seed=42, scope="single", lr=3e-4, ppo_epochs=3, batch_size=256,
                    device="cpu", warm_start=False, belief_coef=0.0, count_coef=0.0, imitation_coef=0.0,
                    prior_strength=None, init_from=None):
    if min(iterations, games_per_iter, ppo_epochs, batch_size, hidden) <= 0 or not math.isfinite(lr) or lr <= 0:
        raise ValueError("positive finite training parameters required")
    if not decoder_supported(decoder) or scope not in {"single", "all"}:
        raise ValueError("unsupported decoder or training scope")
    if any(not math.isfinite(coef) or coef < 0 for coef in (belief_coef, count_coef, imitation_coef)):
        raise ValueError('auxiliary coefficients must be nonnegative and finite')
    auxiliary = bool(belief_coef or count_coef)
    if auxiliary and encoder != 'belief-attention-v1':
        raise ValueError('auxiliary losses require belief-attention-v1')
    if warm_start and init_from is not None:
        raise ValueError('choose warm_start or init_from')
    prior = HeuristicPrior(prior_strength) if prior_strength is not None else None
    parent = registry.champion(role) if init_from is None else init_from
    if registry.get(parent)['role'] != role:
        raise ValueError('initial engine must match the training role')
    config = stable_json({} if encoder_config is None else encoder_config)
    check_encoder(encoder, config)
    check_decoder(decoder)
    snapshot = registry.snapshot()
    generation_key = 1 + max(v["version"] for v in registry.data["versions"].values() if v["role"] == role)
    game = registry.game
    device = resolve_device(device)
    torch.set_num_threads(1)
    torch.manual_seed(seed_for(seed, "model"))
    np.random.seed(seed_for(seed, "numpy") % 2**32)
    if warm_start or init_from is not None:
        spec = registry.get(parent)
        if (spec["kind"], spec["encoder"], spec["encoder_config"], spec.get("hidden"),
                spec.get("network", "mlp-v1")) != ("ppo", encoder, config, hidden, network):
            raise ValueError("warm start requires the same initial encoder and network architecture")
        _, model, _ = load_policy(registry.checkpoint_path(spec), game=game, device=device)
        if 'policy_prior' in spec:
            model.policy_prior = HeuristicPrior.from_metadata(spec['policy_prior'])
        model.requires_grad_(True)
    else:
        model = create_model(resolve_factory(encoder), context_for(game), config,
                             hidden=hidden, device=device, network=network)
    if prior is not None:
        model.policy_prior = prior
    # All other engines are frozen; only the candidate's on-policy samples are used.
    optimizer = torch.optim.Adam(model.parameters(), lr=lr)
    old_weights = {k: v.detach().clone() for k, v in model.named_parameters()}
    candidate = RoleEngine({"id": f"{role}:training", "role": role,
                            "kind": "ppo", "decoder": decoder}, model,
                           teacher_codec=game.codec if imitation_coef else None)
    loader = EngineLoader(registry, device)
    path = run_dir(registry, "training", role)
    setup = {"role": role, "parent": parent, "encoder": encoder,
             "encoder_config": config, "decoder": decoder, "network": network, "hidden": hidden,
             "headless_protocol": registry.data["game_signature"]["headless_protocol"],
             "scope": scope, "iterations": iterations, "games_per_iter": games_per_iter,
             "seed": seed, "lr": lr, "ppo_epochs": ppo_epochs, "batch_size": batch_size,
             "device": str(device), "warm_start": warm_start, "snapshot": snapshot,
             "belief_coef": belief_coef, "count_coef": count_coef, "imitation_coef": imitation_coef,
             "policy_prior": model.policy_prior.metadata(), "init_from": init_from}
    atomic_json(path / "experiment.json", setup)
    logs = []
    role_ids = {name: i for i, name in enumerate(game.codec.claim_roles)}
    for it in range(iterations):
        started = perf_counter()
        samples, outcomes, rows, labels = [], Counter(), [], []
        for index in range(games_per_iter):
            deal_seed = seed_for(seed, "training-deal", role, generation_key, it, index)
            rng = random.Random(seed_for(deal_seed, "matchmaker"))
            roles = deal_roles(game, deal_seed)
            targets = target_seats(roles, role, rng, scope)
            lineup = lineup_for(roles, snapshot, loader, rng, "mixed")
            for seat in targets:
                lineup[seat] = candidate
            result = run_match(game, seed=deal_seed, roles=roles, lineup=lineup,
                               trained=targets, collect=True)
            rows.append({"seed": deal_seed, "roles": list(roles), "targets": list(targets),
                         "lineup": [x.spec["id"] for x in lineup], "winner": result["winner"],
                         "truncated": result["truncated"], "rounds": result["rounds"],
                         "decisions": result["decision_count"]})
            if result["truncated"]:
                atomic_json(path / "failed_game.json", rows[-1])
                raise RuntimeError(f"truncated training match; see {path}")
            outcomes[result["winner"]] += 1
            for transition in result["transitions"]:
                if transition.on_policy:
                    if transition.role != role:
                        raise RuntimeError("cross-role training sample")
                    samples.append(transition)
                    if auxiliary:
                        # Trusted post-game labels stay separate from policy payloads and rollout.
                        labels.append([role_ids[name] for name in result['roles']])
        if not samples:
            raise RuntimeError("no on-policy decisions; increase game count")
        update = ppo_update(model, optimizer, samples, epochs=ppo_epochs, batch_size=batch_size,
                            role_labels=labels if auxiliary else None, belief_coef=belief_coef,
                            count_coef=count_coef, imitation_coef=imitation_coef)
        logs.append({"iteration": it + 1, "outcomes": dict(outcomes),
                     "complete_games": games_per_iter, "samples_by_role": {role: len(samples)},
                     "environment_decisions": sum(row['decisions'] for row in rows),
                     "wall_seconds": perf_counter() - started,
                     **update, "games": rows})
        atomic_json(path / "training_log.json", logs)
    changed = {k for k, v in model.named_parameters() if not torch.equal(old_weights[k], v)}
    if not changed:
        raise RuntimeError("candidate weights did not update")
    checkpoint = path / "policy.pt"
    save_policy(checkpoint, game, model, encoder, config, hidden, iterations)
    metrics = {"games": iterations * games_per_iter, "samples": sum(x["samples"] for x in logs),
               "weights_changed": bool(changed),
               "encoder_weights_changed": any(x.startswith("encoder.") for x in changed),
               "run": str(path.relative_to(registry.root)), "seed": seed,
               "scope": scope, "snapshot": snapshot, "belief_coef": belief_coef,
               "count_coef": count_coef, "imitation_coef": imitation_coef,
               "policy_prior": model.policy_prior.metadata(), "init_from": init_from}
    name = registry.register(role, kind="ppo", decoder=decoder, checkpoint=checkpoint,
                             parent=parent, training=metrics)
    return {"candidate": name, "metrics": metrics}


def paired_summary(rows, *, bootstrap_seed=0, resamples=2000):
    """One independent initial deal is one paired observation (not each seat).

    Stratified bootstrap over deal pairs, preserving the fixed context mix.
    Truncated pairs remain counted as failures; promotion rejects any.
    """
    valid = [r for r in rows if not r["truncated"]]
    grouped = {c: [r for r in valid if r["context"] == c] for c in CONTEXTS}
    count = len(valid)
    by_context = {}
    for ctx, group in grouped.items():
        n = len(group)
        by_context[ctx] = {"pairs": n,
            "baseline_win_rate": sum(r["baseline_win"] for r in group) / n if n else None,
            "candidate_win_rate": sum(r["candidate_win"] for r in group) / n if n else None,
            "delta": sum(r["candidate_win"] - r["baseline_win"] for r in group) / n if n else None}
    result = {"pairs": len(rows), "valid_pairs": count, "failed_pairs": len(rows)-count,
              "by_context": by_context, "baseline_win_rate": None, "candidate_win_rate": None,
              "delta": None, "ci95": None}
    if not count:
        return result
    base = sum(r["baseline_win"] for r in valid) / count
    cand = sum(r["candidate_win"] for r in valid) / count
    rng = np.random.default_rng(bootstrap_seed)
    boot = np.zeros(resamples)
    for group in grouped.values():
        if not group:
            continue
        diffs = np.array([r["candidate_win"] - r["baseline_win"] for r in group])
        # Batch draws to avoid O(resamples * pair_count) memory at large budgets.
        for start in range(0, resamples, 128):
            stop = min(start + 128, resamples)
            draws = rng.integers(0, len(diffs), size=(stop-start, len(diffs)))
            boot[start:stop] += diffs[draws].sum(axis=1) / count
    result.update(baseline_win_rate=base, candidate_win_rate=cand, delta=cand-base,
                  ci95=[float(x) for x in np.quantile(boot, [.025, .975])])
    return result


def promotion_gate(summaries, *, min_pairs=200, min_delta=.02, max_regression=.05):
    if min_pairs < 200 or not math.isfinite(min_delta) or not 0 <= min_delta <= 1:
        raise ValueError("min_pairs must be >=200 and min_delta in [0,1]")
    if not math.isfinite(max_regression) or not 0 <= max_regression <= 1:
        raise ValueError("max_regression must be in [0, 1]")
    if "single" not in summaries:
        raise ValueError("single-seat evaluation required")
    failures = []
    for scope, stats in summaries.items():
        if stats["failed_pairs"]:
            failures.append(f"{scope}: truncated/failed pairs")
        if stats["valid_pairs"] < min_pairs:
            failures.append(f"{scope}: insufficient valid pairs")
        if any(c["pairs"] < min_pairs // len(CONTEXTS) for c in stats["by_context"].values()):
            failures.append(f"{scope}: insufficient context coverage")
        if any(c["delta"] is None or c["delta"] < -max_regression
               for c in stats["by_context"].values()):
            failures.append(f"{scope}: context regression or missing context")
        if stats["delta"] is None or stats["ci95"] is None:
            failures.append(f"{scope}: missing strength estimate")
        elif scope == "single":
            if stats["delta"] < min_delta or stats["ci95"][0] <= 0:
                failures.append("single: improvement not established")
        elif stats["ci95"][0] < -max_regression:
            failures.append("all: group replacement non-inferiority not established")
    return {"passed": not failures, "reasons": failures, "min_pairs": min_pairs,
            "min_delta": min_delta, "max_regression": max_regression}


def evaluate_candidate(registry, candidate_id, *, pairs=200, seed=10001,
                       device="cpu", greedy=False, promote=False,
                       min_pairs=200, min_delta=.02, max_regression=.05):
    if pairs < len(CONTEXTS):
        raise ValueError("at least 4 pairs are required to cover each context")
    # Validate thresholds before starting costly rollouts.
    promotion_gate({"single": paired_summary([])}, min_pairs=min_pairs,
                   min_delta=min_delta, max_regression=max_regression)
    spec = registry.get(candidate_id)
    role = spec["role"]
    baseline_id = registry.champion(role)
    if candidate_id == baseline_id:
        raise ValueError("candidate must differ from current champion")
    snapshot = registry.snapshot(exclude=(candidate_id,))
    torch.set_num_threads(1)
    loader = EngineLoader(registry, device)
    base, cand = loader.load(baseline_id), loader.load(candidate_id)
    game = registry.game
    scopes = ["single"]
    if sum(r.value == role for r in game.board.roles) > 1:
        scopes.append("all")
    path = run_dir(registry, "evaluation", role)
    summaries, rows = {}, []
    for scope in scopes:
        group = []
        for index in range(pairs):
            context = CONTEXTS[index % len(CONTEXTS)]
            deal_seed = seed_for(seed, "evaluation-deal", candidate_id, scope, index)
            rng = random.Random(seed_for(deal_seed, "matchmaker"))
            roles = deal_roles(game, deal_seed)
            targets = target_seats(roles, role, rng, scope)
            shared = lineup_for(roles, snapshot, loader, rng, context)
            a, b = shared.copy(), shared.copy()
            for seat in targets:
                a[seat], b[seat] = base, cand
            # Same deal seed, frozen teammates/opponents and per-seat RNG
            # streams. After divergent actions, chance-event paths may differ.
            result_a = run_match(game, seed=deal_seed, roles=roles, lineup=a, greedy=greedy)
            result_b = run_match(game, seed=deal_seed, roles=roles, lineup=b, greedy=greedy)
            row = {"scope": scope, "context": context, "seed": deal_seed,
                   "roles": list(roles), "targets": list(targets),
                   "baseline_lineup": [e.spec["id"] for e in a],
                   "candidate_lineup": [e.spec["id"] for e in b],
                   "baseline_winner": result_a["winner"], "candidate_winner": result_b["winner"],
                   "baseline_win": int(result_a["rewards"][targets[0]] > 0),
                   "candidate_win": int(result_b["rewards"][targets[0]] > 0),
                   "baseline_truncated": result_a["truncated"],
                   "candidate_truncated": result_b["truncated"],
                   "truncated": result_a["truncated"] or result_b["truncated"]}
            group.append(row)
        rows.extend(group)
        summaries[scope] = paired_summary(group, bootstrap_seed=seed_for(seed, scope, "bootstrap"))
    gate = promotion_gate(summaries, min_pairs=min_pairs, min_delta=min_delta,
                          max_regression=max_regression)
    report = {"candidate": candidate_id, "baseline": baseline_id, "role": role,
              "seed": seed, "pairs_per_scope": pairs, "greedy": greedy,
              "snapshot": snapshot, "game_signature": registry.data["game_signature"],
              "summaries": summaries, "gate": gate, "games": rows, "promoted": False,
              "report": str((path / "report.json").relative_to(registry.root))}
    report_path = path / "report.json"
    atomic_json(report_path, report)
    if promote and gate["passed"]:
        registry._promote(candidate_id, baseline_id, snapshot, report_path, passed=True)
        report["promoted"] = True
        atomic_json(report_path, report)
    return report


def iterate(root, roles, *, generations=1, pairs=200, seed=42, eval_seed=10001,
            min_pairs=200, min_delta=.02, max_regression=.05, **training):
    if generations <= 0:
        raise ValueError("generations must be positive")
    registry = EngineRegistry(root)
    roles = tuple(roles or registry.roles)
    if len(set(roles)) != len(roles) or any(r not in registry.roles for r in roles):
        raise ValueError("roles must be distinct and present on this board")
    results = []
    # Sequential coordinate updates: each candidate trains against a new
    # frozen snapshot, then is evaluated before proceeding to the next role.
    for generation in range(generations):
        for role in roles:
            trained = train_candidate(registry, role,
                seed=seed_for(seed, "generation", generation, role), **training)
            report = evaluate_candidate(registry, trained["candidate"], pairs=pairs,
                seed=seed_for(eval_seed, "generation", generation, role),
                device=training.get("device", "cpu"), promote=True, min_pairs=min_pairs,
                min_delta=min_delta, max_regression=max_regression)
            results.append({"generation": generation + 1, **trained,
                            "gate": report["gate"], "promoted": report["promoted"],
                            "evaluation": report["report"]})
    return {"results": results, "champions": registry.data["champions"]}
