from dataclasses import replace

import numpy as np
import pytest
import torch

from role_league.engine import EngineLoader
from role_league.manager import train_candidate
from role_league.registry import EngineRegistry
from werewolf_spiel.checkpoint import load_policy, save_policy
from werewolf_spiel.encoded_agent import EncodedAgent, EncodedTransition
from werewolf_spiel.game import make_game
from werewolf_spiel.heuristic_prior import HeuristicPrior
from werewolf_spiel.policy_encoder import context_for, create_model, resolve_factory
from werewolf_spiel.policy_input import PlayerObservation
from werewolf_spiel.ppo import ppo_update


def observation(role, stage, commands, **fields):
    player = 0
    view = {'player': player, 'seat': player, 'role': role, 'round': 1, 'decision_kind': stage,
            'players': [{'seat': i, 'alive': True} for i in range(6)], **fields}
    return PlayerObservation(player, 6, view, (), (), (), tuple(c[0] for c in commands), commands)


def test_wolf_prior_is_soft_and_respects_coordination():
    obs = observation('wolf', 'wolf_finalize', ((7, 'confirm', None), (2, 'revise', 3),
                      (1, 'revise', -1)), team_mates=[1], wolf_points={0: 1, 1: 1})
    prior = HeuristicPrior(1)
    scores = torch.tensor(prior.biases(obs))
    another = replace(obs, view={**obs.view, 'wolf_points': {0: 1, 1: 3}})
    assert scores[0] > prior.biases(another)[0]  # deliberate teammate agreement
    assert scores[0] < scores[1]
    assert bool((scores.softmax(0) > 0).all())
    # Model logits can favor a tactical friendly target even with the prior active.
    assert int((scores + torch.tensor([8.0, 0.0, 0.0])).argmax()) == 0
    assert HeuristicPrior().biases(obs) is None


def test_seer_prior_only_uses_visible_and_legal_investigations():
    commands = ((8, 'vote', 3), (1, 'vote', -1), (2, 'vote', 4), (4, 'vote', 1))
    vote = observation('seer', 'vote', commands, investigations={3: True, 4: False, 5: True})
    scores = HeuristicPrior(1).biases(vote)
    assert scores[0] > scores[3] > scores[1] > scores[2]
    vote = replace(vote, view={**vote.view, 'investigations': {5: True}})
    assert HeuristicPrior(1).biases(vote) == (0., 0., 0., 0.)
    night = observation('seer', 'seer_pick', ((6, 'investigate', 0), (3, 'investigate', 4),
                        (2, 'skip', None), (9, 'investigate', 1)), investigations={4: True})
    assert all(score < 0 for score in HeuristicPrior(1).biases(night)[:3])
    assert HeuristicPrior(1).biases(night)[-1] == 0.


def test_biased_rollout_and_first_ppo_minibatch_have_same_distribution():
    game = make_game(6)
    model = create_model(resolve_factory('baseline'), context_for(game), {}, hidden=8)
    model.policy_prior = HeuristicPrior(1.0)
    obs = observation('wolf', 'vote', ((6, 'vote', 1), (1, 'vote', 3),
                      (8, 'vote', -1)), team_mates=[1])
    agent = EncodedAgent(model, seed=36)
    decision, payload = agent.decide(obs)
    with torch.no_grad():
        logits, _ = model(model.collate([payload]))
    adjusted = torch.distributions.Categorical(logits=logits[0, list(obs.legal_actions)]
                                              + torch.tensor(decision.action_bias))
    index = obs.legal_actions.index(decision.action)
    assert decision.log_prob == pytest.approx(float(adjusted.log_prob(torch.tensor(index))), abs=1e-6)
    sample = EncodedTransition(0, 'wolf', payload, obs.legal_actions, decision.action,
                               decision.log_prob, decision.value, True, reward=1.,
                               action_bias=decision.action_bias)
    result = ppo_update(model, torch.optim.SGD(model.parameters(), lr=0), [sample], epochs=1)
    assert result['entropy'] == pytest.approx(float(adjusted.entropy()), abs=1e-6)
    assert np.isfinite(result['loss'])


def test_checkpoint_prior_override_and_continuation_round_trip(tmp_path):
    league = EngineRegistry.initialize(tmp_path, 6)
    model = create_model(resolve_factory('baseline'), context_for(league.game), {}, hidden=8)
    ckpt = tmp_path / 'original.pt'
    save_policy(ckpt, league.game, model, 'baseline', {}, 8, 0)
    old = league.register('seer', kind='ppo', checkpoint=ckpt)
    biased = league.register('seer', kind='ppo', checkpoint=ckpt, prior_strength=1.)
    loader = EngineLoader(league)
    assert loader.load(biased).bind(42).policy_prior.strength == 1.
    assert loader.load(old).bind(42).policy_prior.strength == 0.
    outcome = train_candidate(league, 'seer', init_from=biased, hidden=8,
                              iterations=1, games_per_iter=3, ppo_epochs=1)
    new = league.get(outcome['candidate'])
    assert new['parent'] == biased
    assert new['policy_prior'] == HeuristicPrior(1.).metadata()
    _, loaded, _ = load_policy(league.checkpoint_path(new))
    assert loaded.policy_prior == HeuristicPrior(1.)
