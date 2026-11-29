"""Contract tests. Run with actual pyspiel and original repo for release gate.

When PYTHONPATH includes tests/spiel_stubs these tests are only shim smoke
checks and must NOT be advertised as real OpenSpiel or rules-equivalence tests.
"""
import copy
import json
import random
from collections import Counter

import pytest

from werewolf_spiel.game import make_game


def deal_all(state, rng):
    game=state.get_game()
    while state._env is None:
        outcomes=state.chance_outcomes()
        assert abs(sum(p for _,p in outcomes)-1) < 1e-8
        a,p=zip(*outcomes)
        state.apply_action(rng.choices(a,weights=p)[0])
    assert Counter(state._assigned_roles)==Counter(r.value for r in game.board.roles)


@pytest.mark.parametrize('n',[6,9,12,15])
def test_all_roles_and_headless_games(n):
    rng=random.Random(42+n)
    game=make_game(n)
    state=game.new_initial_state()
    deal_all(state,rng)
    previous=0
    for _ in range(game.max_game_length()):
        if state.is_terminal():break
        if state.is_chance_node():
            opts=state.chance_outcomes()
            a,p=zip(*opts)
            selected=rng.choices(a,weights=p)[0]
        else:
            who=state.current_player()
            choices=state.legal_actions()
            assert choices==sorted(set(choices))
            assert choices
            assert 0<=who<n
            selected=rng.choice(choices)
            previous+=1
        state.apply_action(selected)
    assert state.is_terminal()
    assert not state._env.truncated
    assert previous>0
    assert set(state.returns()) <= {-1.0,1.0}


def test_role_assignment_weighted():
    game=make_game(9)
    s=game.new_initial_state()
    expected=Counter(r.value for r in game.board.roles)
    probs={game.role_vocabulary[action]:p for action,p in s.chance_outcomes()}
    for r,count in expected.items():
        assert probs[r]==pytest.approx(count/9.0)


def test_invalid_role_deal_does_not_change_state():
    game = make_game(6)
    state = game.new_initial_state()
    outcomes = state.chance_outcomes()
    for action in (-2, len(game.role_vocabulary), game.role_to_action['idiot']):
        with pytest.raises(ValueError, match='illegal role'):
            state.apply_action(action)
        assert state.chance_outcomes() == outcomes
        assert state.history() == []
        assert state._assigned_roles == []
    state.apply_action(outcomes[0][0])
    assert len(state.history()) == 1


def test_hidden_roles_and_wolf_team():
    game=make_game(9)
    s=game.new_initial_state()
    deal_all(s,random.Random(11))
    roles=s._assigned_roles
    for i,role in enumerate(roles):
        obs=json.loads(s.observation_string(i))
        assert obs['role']==role
        assert 'kind' not in obs['players'][0]
        if role=='wolf':
            assert sorted(obs['team_mates'])==sorted(
                j for j,rr in enumerate(roles) if rr=='wolf' and j!=i)
        else:
            assert 'team_mates' not in obs
            assert 'wolf_points' not in obs
        assert 'night_victim' not in obs or role=='witch'


def test_clone_is_independent_and_replayable():
    game=make_game(6)
    s=game.new_initial_state()
    rng=random.Random(13)
    for _ in range(15):
        if s.is_terminal():break
        if s.is_chance_node():
            a,p=zip(*s.chance_outcomes())
            action=rng.choices(a,weights=p)[0]
        else:
            action=rng.choice(s.legal_actions())
        s.apply_action(action)
    c=s.clone()
    assert c.current_player()==s.current_player()
    if not s.is_chance_node() and not s.is_terminal():
        assert c.legal_actions()==s.legal_actions()
    for i in range(6):
        assert c.information_state_string(i)==s.information_state_string(i)
    # Changing the clone cannot mutate the original.
    before=len(s.history())
    if not c.is_terminal():
        if c.is_chance_node(): action=c.chance_outcomes()[0][0]
        else:action=c.legal_actions()[0]
        c.apply_action(action)
    assert len(s.history())==before


def test_secret_vote_changes_observation_only_after_publication():
    import torch
    from full_train.actions import Command
    from werewolf_spiel.policy_encoder import context_for, create_model, resolve_factory
    from werewolf_spiel.policy_input import player_observation

    game=make_game(6)
    s=game.new_initial_state()
    for role in ('wolf', 'villager', 'wolf', 'villager', 'seer', 'witch'):
        s.apply_action(game.role_to_action[role])
    for kind, target in [('kill', -1)] * 2 + [('confirm', None)] * 2 + [('pass', None)] * 2 + [('skip', None)]:
        s.apply_action(game.codec.encode(Command(kind, target)))
    while s.is_chance_node():
        s.apply_action(s.chance_outcomes()[0][0])
    for _ in range(game.num_players()):
        s.apply_action(game.codec.encode(Command('say_pass')))
    assert s._env.g.phase.value == 'vote'

    voter = s.current_player()
    other_seat = player_observation(s, voter)
    a, b = s.clone(), s.clone()
    for state, target in [(a, 2), (b, 3)]:
        state.apply_action(game.codec.encode(Command('vote', target)))
        assert state._env.g.votes[voter] == target

    observer = a.current_player()
    assert observer == b.current_player() and observer != voter
    assert a.information_state_string(observer) == b.information_state_string(observer)
    seen_a, seen_b = [player_observation(state, observer) for state in (a, b)]
    assert seen_a == seen_b
    model = create_model(resolve_factory('speech-gru'), context_for(game), {'dim': 8}, hidden=16)
    with torch.no_grad():
        before, _ = model(model.collate([model.prepare(seen_a)]))
        model.prepare(other_seat)
        after, _ = model(model.collate([model.prepare(seen_b)]))
    torch.testing.assert_close(before, after)

    for state, target in [(a, 2), (b, 3)]:
        for _ in range(game.num_players() - 1):
            state.apply_action(game.codec.encode(Command('vote', 4)))
        view = json.loads(state.observation_string(observer))
        assert view['vote_patterns'][0]['votes'][str(voter)] == target


def test_internal_discrete_chance_is_replayable():
    from werewolf_spiel.chance import ChanceTape, NeedChance
    rng=ChanceTape(())
    with pytest.raises(NeedChance) as error:
        rng.choice(['a','b','c'])
    assert error.value.count == 3
    rng=ChanceTape((2,1))
    assert rng.choice(['a','b','c'])=='c'
    assert rng.getrandbits(1)==1


def test_ruleset_plugin_arguments():
    from engine import make_board, Rules
    from full_train.actions import Command
    board=make_board(0,6)
    rules=Rules(guard_can_self_guard=False)
    game=make_game(6,board=board,rules=rules,
                   stage_handlers={},extra_commands=(Command('custom',1),))
    state=game.new_initial_state()
    deal_all(state,random.Random(2))
    assert state._env.g.rules.guard_can_self_guard is False
    assert Command('custom',1) in game.codec.id_to_command


def test_stochastic_engine_operation_becomes_explicit_chance():
    # Force two conflicting wolf targets. The original engine only asks for
    # chance when the highest counts tie, unlike the old test double.
    from full_train.actions import Command
    rng = random.Random(123)
    s = make_game(6).new_initial_state()
    deal_all(s, rng)
    game = s.get_game()
    wolves = [i for i, r in enumerate(s._assigned_roles) if r == 'wolf']
    targets = [i for i, r in enumerate(s._assigned_roles) if r != 'wolf']
    for _ in range(20):
        if s._pending is not None:
            pending = copy.deepcopy(s._pending)
            state_before = s._env.g.round
            assert s.is_chance_node()
            opts = s.chance_outcomes()
            assert len(opts) == pending.need.count == 2
            assert sum(prob for _, prob in opts) == pytest.approx(1.0)
            assert s._env.g.round == state_before
            assert s.information_state_string(who) == info_before
            assert s.clone().information_state_string(who) == info_before
            with pytest.raises(ValueError, match='illegal random outcome'):
                s.apply_action(len(opts))
            assert s.chance_outcomes() == opts
            assert s.information_state_string(who) == info_before
            s.apply_action(opts[0][0])
            assert s._env is not None
            own_decisions = json.loads(s.information_state_string(who))['own_decisions']
            assert len(own_decisions) == len(json.loads(info_before)['own_decisions']) + 1
            return
        assert not s.is_terminal()
        task = s._env.current_task()
        if task.kind == 'wolf_pick':
            action = game.codec.encode(Command('kill', targets[wolves.index(task.actor)]))
        elif task.kind == 'wolf_finalize':
            action = game.codec.encode(Command('confirm'))
        else:
            action = rng.choice(s.legal_actions())
        assert action in s.legal_actions()
        who = s.current_player()
        info_before = s.information_state_string(who)
        s.apply_action(action)
    pytest.fail('conflicting wolf picks did not produce explicit chance')


@pytest.mark.parametrize(('final_target', 'knife'), [(4, 4), (-1, -1)])
def test_wolf_proposals_are_private_and_final_choices_settle_once(final_target, knife):
    from full_train.actions import Command

    game = make_game(9)
    state = game.new_initial_state()
    for role in ('wolf', 'wolf', 'wolf', 'seer', 'witch', 'hunter', 'villager', 'villager', 'villager'):
        state.apply_action(game.role_to_action[role])
    for target in (3, 4, 5):
        assert state._env.current_task().kind == 'wolf_pick'
        state.apply_action(game.codec.encode(Command('kill', target)))
        assert state._env.g.night['kill'] is None
        assert all(p.alive for p in state._env.g.players)
        assert 'wolf_points' not in json.loads(state.observation_string(4))
    wolf_view = json.loads(state.observation_string(0))
    assert wolf_view['wolf_points'] == {'0': 3, '1': 4, '2': 5}
    for target in (final_target, final_target, -1):
        assert state._env.current_task().kind == 'wolf_finalize'
        state.apply_action(game.codec.encode(Command('revise', target)))
    assert state._env.g.night['kill'] == knife
    assert state._env.g.night['kill_settled']
    assert all(p.alive for p in state._env.g.players)


def test_registry_load_game_accepts_player_params():
    import pyspiel
    game=pyspiel.load_game('python_werewolf_original',{'players':12})
    assert game.num_players()==12


@pytest.mark.parametrize(
    ("action", "investigations", "confirmed"),
    [
        (("investigate", 0), {"0": True}, True),
        (("investigate", 1), {"1": False}, True),
        (("skip", None), {}, False),
    ],
)
def test_seer_commits_once_and_retains_investigations(action, investigations, confirmed):
    from full_train.actions import Command

    game = make_game(6)
    state = game.new_initial_state()
    for role in ("wolf", "villager", "wolf", "villager", "seer", "witch"):
        state.apply_action(game.role_to_action[role])
    def apply(kind, target=None):
        state.apply_action(game.codec.encode(Command(kind, target)))
        while state.is_chance_node():
            state.apply_action(state.chance_outcomes()[0][0])

    def reach_seer():
        for kind, target in [("kill", -1)] * 2 + [("confirm", None)] * 2 + [("pass", None)] * 2:
            apply(kind, target)

    reach_seer()
    assert state.current_player() == 4
    assert json.loads(state.observation_string(4))["investigations"] == {}
    assert {game.codec.decode(a).kind for a in state.legal_actions()} == {"investigate", "skip"}
    apply(*action)
    assert state._env.current_task().kind == "discuss"
    for invalid in (Command("investigate", 2), Command("retarget", 2), Command("confirm")):
        with pytest.raises(ValueError, match="illegal action"):
            state.apply_action(game.codec.encode(invalid))
    assert json.loads(state.observation_string(4))["investigations"] == investigations
    assert state._env.g.night.get("seer_confirmed", False) is confirmed
    for seat in (0, 1, 2, 3, 5):
        assert "investigations" not in json.loads(state.observation_string(seat))
        history = json.loads(state.information_state_string(seat))["visible_sequence"]
        assert all("investigations" not in json.loads(event) for event in history)
    assert state.information_state_string(4) == state.clone().information_state_string(4)
    for _ in range(6):
        apply("say_pass")
    for _ in range(6):
        apply("vote", -1)
    reach_seer()
    assert state._env.g.round == 2
    apply("skip")
    assert json.loads(state.observation_string(4))["investigations"] == investigations


@pytest.mark.parametrize('encoder_name', ['baseline', 'player-attention-v1', 'belief-attention-v1', 'event-attention-v1'])
def test_seer_observation_before_commit_is_independent_of_hidden_roles(encoder_name):
    import torch
    from full_train.actions import Command
    from werewolf_spiel.policy_encoder import context_for, create_model, resolve_factory
    from werewolf_spiel.policy_input import player_observation

    game = make_game(6)
    worlds = []
    for first_two in [("wolf", "villager"), ("villager", "wolf")]:
        state = game.new_initial_state()
        for role in (*first_two, "wolf", "villager", "seer", "witch"):
            state.apply_action(game.role_to_action[role])
        for kind, target in (
            [("kill", -1)] * 2 + [("confirm", None)] * 2
            + [("pass", None)] * 2
        ):
            state.apply_action(game.codec.encode(Command(kind, target)))
        worlds.append(state)

    a, b = worlds
    assert a.information_state_string(4) == b.information_state_string(4)
    observations = [player_observation(state, 4) for state in worlds]
    assert observations[0] == observations[1]
    model = create_model(resolve_factory(encoder_name), context_for(game), {}, hidden=16)
    encoder = model.encoder
    batch = encoder.collate([encoder.prepare(obs) for obs in observations])
    with torch.no_grad():
        features = encoder(batch)
        logits, _ = model(batch)
    torch.testing.assert_close(features[0], features[1])
    torch.testing.assert_close(logits[0], logits[1])
    if encoder_name == 'belief-attention-v1':
        from dataclasses import replace

        with torch.no_grad():
            _, _, belief = model.forward_with_belief(batch)
            visible = replace(observations[0], view={**observations[0].view,
                                                     'investigations': {0: True, 1: False}})
            _, _, after = model.forward_with_belief(model.collate([model.prepare(visible)]))
        roles = game.codec.claim_roles
        assert torch.count_nonzero(belief[..., roles.index('guard')]) == 0
        assert belief[0, 4, roles.index('seer')] == 1
        assert after[0, 0, roles.index('wolf')] == 1
        assert after[0, 1, roles.index('wolf')] == 0
        assert torch.count_nonzero(after[0, 1]) > 1
        torch.testing.assert_close(belief.sum(-1), torch.ones_like(belief.sum(-1)))
