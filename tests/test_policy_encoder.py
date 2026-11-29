"""Contract/smoke fixtures only: not proposed strategic encoders."""
import math
import random
import pytest
import torch
from torch import nn
from torch.nn.utils.rnn import pad_sequence

from werewolf_spiel.encoded_agent import EncodedAgent
from werewolf_spiel.game import make_game
from werewolf_spiel.policy_encoder import (PolicyEncoder, BaselineEncoder,
    context_for, create_model, snapshot_payload)
from werewolf_spiel.policy_input import player_observation
from werewolf_spiel.ppo import ppo_update
from werewolf_spiel.train_ppo import play, train


class FrozenFixture(PolicyEncoder):
    name = 'test_frozen'
    version = '1'

    def __init__(self, dim):
        super().__init__(dim)
        self.calls = 0

    def prepare(self, obs):
        self.calls += 1
        return [float(obs.view['round']) / 20] * self.output_dim

    def collate(self, rows):
        return torch.tensor(rows, dtype=torch.float32)

    def forward(self, batch):
        return batch


class RaggedFixture(PolicyEncoder):
    name = 'test_ragged'
    version = '1'

    def __init__(self, context, dim):
        super().__init__(dim)
        self.embed = nn.Embedding(context.num_players + 2, dim, padding_idx=0)

    def prepare(self, obs):
        # Variable-length, nested data with a nonempty prefix. No semantics.
        return {'ids': [obs.player + 1] +
                       [s['seat'] + 1 for s in obs.public_speeches]}

    def collate(self, rows):
        seq = pad_sequence([torch.tensor(r['ids'], dtype=torch.long) for r in rows],
                           batch_first=True, padding_value=0)
        return {'tokens': seq, 'mask': seq != 0}

    def forward(self, batch):
        x = self.embed(batch['tokens'])
        return (x * batch['mask'].unsqueeze(-1)).sum(1) / batch['mask'].sum(1, keepdim=True)


def frozen_factory(context, config):
    return FrozenFixture(int(config.get('dim', 13)))


def ragged_factory(context, config):
    return RaggedFixture(context, int(config.get('dim', 19)))


def decision_state(n):
    s = make_game(n).new_initial_state()
    rng = random.Random(22)
    while s.is_chance_node():
        ids, probs = zip(*s.chance_outcomes())
        s.apply_action(rng.choices(ids, weights=probs)[0])
    return s


def test_player_input_baseline_and_detached():
    game = make_game(9)
    s = decision_state(9)
    player = s.current_player()
    x = player_observation(s, player)
    assert x.view['role'] == s._assigned_roles[player]
    assert all('role' not in p and 'kind' not in p for p in x.view['players'])
    assert x.legal_actions == tuple(s.legal_actions())
    assert all(a[0] in x.legal_actions for a in x.legal_commands)
    import numpy as np
    baseline = BaselineEncoder(context_for(game))
    np.testing.assert_allclose(baseline.prepare(x), s.observation_tensor(player))
    x.view['players'][0]['alive'] = 'mutated'
    assert s._env.visible_view(player)['players'][0]['alive'] != 'mutated'
    with pytest.raises(ValueError):
        player_observation(s, (player+1) % 9)


def test_frozen_preprocess_not_recalled_by_ppo():
    game = make_game(6)
    model = create_model(frozen_factory, context_for(game), {})
    agents = [EncodedAgent(model) for _ in range(6)]
    result = play(game, seed=13, agents=agents)
    assert not result['truncated']
    rows = result['transitions']
    assert len(rows) > 0 and model.encoder.calls == len(rows)
    update = ppo_update(model, torch.optim.Adam(model.parameters(), lr=.001),
                        rows, epochs=2, batch_size=16)
    assert model.encoder.calls == len(rows)
    assert math.isfinite(update['loss'])


def test_ragged_encoder_forward_gradient():
    ctx = context_for(make_game(6))
    model = create_model(ragged_factory, ctx, {'dim': 19})
    batch = model.collate([{'ids': [1,2]}, {'ids': [3]}])
    logits, values = model(batch)
    assert logits.shape == (2, ctx.num_actions)
    assert values.shape == (2,)
    values.sum().backward()
    assert model.encoder.embed.weight.grad.abs().sum() > 0


@pytest.mark.parametrize('factory,dim,learnable', [
    (frozen_factory,13,False),(ragged_factory,19,True)])
@pytest.mark.parametrize('players',[6,9,12,15])
def test_multiplayer_training(factory, dim, learnable, players, tmp_path):
    result = train(players=players,iterations=2,games_per_iter=3,seed=42,
                   out=tmp_path, encoder=factory, encoder_config={'dim':dim})
    assert result['encoder_schema']['output_dim'] == dim
    assert result['weights_changed']
    assert result['encoder_weights_changed'] == learnable
    assert all(i['samples'] > 0 and math.isfinite(i['loss']) for i in result['history'])
    ckpt = torch.load(tmp_path/'policy_latest.pt',weights_only=True)
    assert ckpt['encoder_schema']['output_dim'] == dim
    game = make_game(players)
    restored = create_model(factory,context_for(game),ckpt['encoder_config'])
    restored.load_state_dict(ckpt['state_dict'],strict=True)


def test_snapshot_severs_computation_graph():
    x = torch.ones(2, requires_grad=True)
    y = snapshot_payload({'x':x})['x']
    assert not y.requires_grad and y.data_ptr() != x.data_ptr()
    with pytest.raises(TypeError):
        snapshot_payload(object())
