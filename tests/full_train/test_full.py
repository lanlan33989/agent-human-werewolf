"""Contract smoke against TEST DOUBLE, not evidence of production equivalence."""
import importlib.util
from pathlib import Path
import sys

import pytest

from full_train.env import FullWerewolfEnv
from full_train.ir import FullGameIR
from full_train.agents import RandomAgent,RuleAgent
from full_train.runner import play_match


@pytest.fixture(autouse=True)
def use_contract_stubs(monkeypatch):
    stub_dir = Path(__file__).parent / 'stubs'
    for name in ('engine', 'night_script'):
        spec = importlib.util.spec_from_file_location(name, stub_dir / f'{name}.py')
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, name, module)
        spec.loader.exec_module(module)


def test_full_6_9_12():
    for n in (6,9,12):
        for seed in range(5):
            result=play_match(players=n,seed=seed,
                agents=[RuleAgent(seed*100+i) for i in range(n)])
            assert result.winner in ('wolf','good') and not result.truncated, (n,seed,result)
            assert result.decisions>0
            assert len(result.rewards)==n
            assert set(result.roles).issuperset({'wolf','witch','seer'})


def test_clone_and_private_views():
    env=FullWerewolfEnv(players=9,seed=11)
    player=env.current_actor()
    x=env.observation(player)
    assert x.shape==(env.observation_size,)
    view=env.visible_view(player)
    assert all('kind' not in p for p in view['players'])
    assert all('role' not in p for p in view['players'])
    clone=env.clone()
    assert clone.current_actor()==player
    assert clone.legal_actions(player)==env.legal_actions(player)
    assert clone.information_state(player)==env.information_state(player)
    a=env.legal_actions(player)[0]
    clone.apply(player,a)
    assert clone.decision_count==env.decision_count+1


def test_hidden_voting_and_rewards():
    env=FullWerewolfEnv(players=6,seed=0)
    saw_vote=False
    while not env.is_terminal():
        s=env.current_actor()
        if env.g.phase.value=='vote':
            before=tuple(str(env.visible_view(p).get('vote_patterns')) for p in range(6))
            a=env.legal_actions(s)[0]
            env.apply(s,a)
            if env.g.phase.value=='vote':
                after=tuple(str(env.visible_view(p).get('vote_patterns')) for p in range(6))
                assert before==after, 'unresolved ballot leaked into public view'
            saw_vote=True
        else:
            
            legal=env.legal_actions(s)
            defaults=[a for a in legal if (env.codec.decode(a).kind,env.codec.decode(a).target)
                      in (('kill',-1),('guard',-1),('pass',None),('skip',None),('confirm',None))]
            env.apply(s, defaults[0] if defaults else legal[0])
    assert saw_vote
    assert all(v in (-1.,1.,0.) for v in env.returns())


def test_ir_multi_seat_contract():
    ir=FullGameIR(players=6)
    x=ir.new_state(seed=17)
    assert x.spec.num_actions>19
    while not x.is_terminal():
        s=x.current_player()
        legal=x.legal_actions(s)
        assert len(set(legal))==len(legal)
        assert len(x.observation(s))==x.spec.obs_size
        x.apply_action(legal[0])
    assert len(x.returns())==6


def test_seed_replay_deterministic():
    n=9
    def run():
        return play_match(players=n,seed=120,
            agents=[RuleAgent(123+i) for i in range(n)])
    a,b=run(),run()
    assert a.roles==b.roles
    assert a.winner==b.winner
    assert [(t.seat,t.action) for t in a.transitions]==[(t.seat,t.action) for t in b.transitions]


def test_agents_cannot_act_as_other_seat():
    env=FullWerewolfEnv(players=6,seed=33)
    actor=env.current_actor()
    other=(actor+1)%6
    assert env.legal_actions(other)==[]
    with pytest.raises(ValueError):
        env.apply(other,env.legal_actions(actor)[0])
