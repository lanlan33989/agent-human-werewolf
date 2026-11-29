"""Compare immutable engine versions on one materialized set of paired deals."""
from __future__ import annotations

from itertools import combinations
import json
from pathlib import Path
import random

import torch

from werewolf_spiel.checkpoint import atomic_json
from .engine import EngineLoader
from .manager import CONTEXTS, paired_summary, run_dir
from .matchmaking import baseline_engine, deal_roles, lineup_for, run_match, seed_for, target_seats


def frozen_opponents(registry, scenarios):
    versions = {version for row in scenarios for version in row['opponents'] if version is not None}
    return {version: registry.get(version) for version in sorted(versions)
            if version.rsplit(':', 1)[-1] not in {'rule', 'random'}}


def make_scenarios(registry, loader, role, versions, pairs, seed):
    if pairs < len(CONTEXTS):
        raise ValueError('each scope needs at least four scenarios')
    game = registry.game
    scopes = ['single', 'all'] if sum(r.value == role for r in game.board.roles) > 1 else ['single']
    snapshot = registry.snapshot(exclude=versions)
    rows = []
    for scope in scopes:
        for index in range(pairs):
            context = CONTEXTS[index % len(CONTEXTS)]
            deal_seed = seed_for(seed, 'comparison-deal', role, scope, index)
            rng = random.Random(seed_for(deal_seed, 'matchmaker'))
            roles = deal_roles(game, deal_seed)
            targets = target_seats(roles, role, rng, scope)
            lineup = lineup_for(roles, snapshot, loader, rng, context)
            rows.append({'id': f'{scope}-{index}', 'scope': scope, 'context': context, 'seed': deal_seed,
                         'roles': list(roles), 'targets': list(targets),
                         'opponents': [None if seat in targets else engine.spec['id']
                                       for seat, engine in enumerate(lineup)]})
    return {'role': role, 'seed': seed, 'game_signature': registry.data['game_signature'],
            'snapshot': snapshot, 'scenarios': rows, 'opponent_specs': frozen_opponents(registry, rows)}


def _opponent(loader, role, version):
    if version in (f'{role}:random', f'{role}:rule'):
        return baseline_engine(role, version.split(':')[1])
    return loader.load(version)


def compare_versions(registry, versions, *, pairs=200, seed=10001, device='cpu', scenario_file=None):
    versions = tuple(versions)
    if len(versions) < 2 or len(set(versions)) != len(versions):
        raise ValueError('provide at least two distinct engine versions')
    roles = {registry.get(version)['role'] for version in versions}
    if len(roles) != 1:
        raise ValueError('versions must be for the same role')
    role = roles.pop()
    torch.set_num_threads(1)
    loader = EngineLoader(registry, device)
    if scenario_file is None:
        plan = make_scenarios(registry, loader, role, versions, pairs, seed)
    else:
        plan = json.loads(Path(scenario_file).read_text(encoding='utf-8'))
    if plan['role'] != role or plan['game_signature'] != registry.data['game_signature']:
        raise ValueError('scenario role or game signature differs from registry')
    if plan.get('opponent_specs') != frozen_opponents(registry, plan['scenarios']):
        raise ValueError('scenario opponent versions differ from registry')
    path = run_dir(registry, 'comparison', role)
    atomic_json(path / 'scenarios.json', plan)
    outcomes = []
    candidates = {version: loader.load(version) for version in versions}
    game = registry.game
    frozen_champion = plan['snapshot']['champions'][role]
    for scenario in plan['scenarios']:
        targets = scenario['targets']
        if any(version in candidates and version != frozen_champion
               for version in scenario['opponents']):
            raise ValueError('evaluation candidates cannot enter the opposing lineup')
        if (not targets or any(scenario['roles'][seat] != role for seat in targets)
                or any((engine is None) != (seat in targets)
                       for seat, engine in enumerate(scenario['opponents']))):
            raise ValueError('invalid scenario target positions')
        shared = [_opponent(loader, seat_role, engine) if engine else None
                  for seat_role, engine in zip(scenario['roles'], scenario['opponents'], strict=True)]
        results = {}
        for version, candidate in candidates.items():
            lineup = shared.copy()
            for seat in targets:
                lineup[seat] = candidate
            try:
                result = run_match(game, seed=scenario['seed'], roles=scenario['roles'], lineup=lineup)
            except (ValueError, RuntimeError, FloatingPointError) as error:
                results[version] = {'win': None, 'failure': f'{type(error).__name__}: {error}'}
            else:
                results[version] = {'win': None, 'failure': 'truncated'} if result['truncated'] else {
                    'win': int(result['rewards'][targets[0]] > 0), 'winner': result['winner'],
                    'decisions': result['decision_count'], 'failure': None}
        outcomes.append({'id': scenario['id'], 'scope': scenario['scope'],
                         'context': scenario['context'], 'results': results})
    comparisons = []
    for baseline, candidate in combinations(versions, 2):
        by_scope = {}
        for scope in dict.fromkeys(row['scope'] for row in outcomes):
            rows = []
            for row in outcomes:
                if row['scope'] != scope:
                    continue
                a, b = (row['results'][version]['win'] for version in (baseline, candidate))
                rows.append({'context': row['context'], 'baseline_win': a, 'candidate_win': b,
                             'truncated': a is None or b is None})
            by_scope[scope] = paired_summary(rows, bootstrap_seed=seed_for(plan['seed'], 'matrix', scope))
        comparisons.append({'baseline': baseline, 'candidate': candidate, 'summaries': by_scope})
    report = {'role': role, 'versions': list(versions), 'seed': plan['seed'],
              'game_signature': plan['game_signature'], 'comparisons': comparisons, 'outcomes': outcomes,
              'scenario_file': (path / 'scenarios.json').relative_to(registry.root).as_posix(),
              'report': (path / 'report.json').relative_to(registry.root).as_posix()}
    atomic_json(path / 'report.json', report)
    return report
