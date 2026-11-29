"""Integration and privacy tests of the executable V4 project."""
from __future__ import annotations

import math
from dataclasses import replace
import numpy as np
import pytest
import torch

from werewolf_language import RuleEncoder
from werewolf_spiel.checkpoint import load_policy, read_checkpoint, restore_policy
from werewolf_spiel.game import make_game
from werewolf_spiel.language_adapter import LanguageV2PolicyEncoder
from werewolf_spiel.policy_encoder import context_for, create_model, resolve_factory
from werewolf_spiel.policy_input import PlayerObservation
from werewolf_spiel.arena import evaluate
from werewolf_spiel.train_ppo import train


class Recorder(RuleEncoder):
    def __init__(self, dim):
        super().__init__(lexical_dim=dim)
        self.requests = []

    def encode(self, request):
        self.requests.append(request)
        return super().encode(request)


def observation(speeches, player, role):
    return PlayerObservation(
        player=player, num_players=6, view={"seat": player, "role": role, "PRIVATE_MARKER": "secret"},
        public_speeches=tuple(speeches),
        visible_history=({"PRIVATE_HISTORY": "secret"},), own_decisions=({"SECRET": "secret"},),
        legal_actions=(0,), legal_commands=((0, "say_pass", None),))


def test_language_bridge_public_only_cache():
    rec = Recorder(8)
    encoder = LanguageV2PolicyEncoder(context_for(make_game(6)), rec,
                                      embedding_dim=8, include_baseline=False)
    one = {"seat":1, "round":1, "text":"我怀疑3号"}
    two = {"seat":2, "round":1, "text":"我支持2号"}
    three = {**one, "text":"我怀疑4号"}
    a = encoder.prepare(observation([one, two], 0, "wolf"))
    b = encoder.prepare(observation([one, two], 3, "seer"))
    np.testing.assert_array_equal(a,b)
    assert len(rec.requests) == 2
    assert encoder.cache_hits == 2
    assert rec.requests[0].context == {}
    assert rec.requests[1].visible_history[0].text == one["text"]
    assert "secret" not in repr(rec.requests)
    encoder.prepare(observation([three, two], 0, "wolf"))
    # Second speech has identical content/position but a different causal history.
    assert len(rec.requests) == 4
    assert rec.requests[1].utterance.source_id != rec.requests[3].utterance.source_id


def test_language_fails_closed():
    class Failure(Recorder):
        def encode(self, req):
            return replace(super().encode(req), status="fallback")
    enc = LanguageV2PolicyEncoder(context_for(make_game(6)), Failure(8),
                                  embedding_dim=8, include_baseline=False)
    with pytest.raises(RuntimeError, match="explicit fallback"):
        enc.prepare(observation([{"seat":1, "round":1, "text":"text"}],0,"wolf"))
    other = LanguageV2PolicyEncoder(context_for(make_game(6)), Failure(8),
                                    embedding_dim=8, include_baseline=False, failure="fallback")
    assert np.isfinite(other.prepare(observation(
        [{"seat":1, "round":1, "text":"text"}],0,"wolf"))).all()
    assert other.fallbacks == 1


def test_built_ins_load_and_cross_encoder_arena(tmp_path):
    a, b = tmp_path/"a", tmp_path/"b"
    first = train(players=6, iterations=2, games_per_iter=2, seed=11,
                  encoder="language-v2", encoder_config={"embedding_dim":8},
                  out=a, hidden=32)
    second = train(players=6, iterations=2, games_per_iter=2, seed=12,
                   encoder="example-sequence", encoder_config={"dim":17},
                   out=b, hidden=48)
    assert first["weights_changed"] and not first["encoder_weights_changed"]
    assert second["weights_changed"] and second["encoder_weights_changed"]
    g, p, meta = load_policy(b/"policy_latest.pt")
    assert p.encoder.output_dim == 17 and p.body[0].out_features == 48
    with pytest.raises(ValueError, match="schema mismatch"):
        load_policy(b/"policy_latest.pt",game=make_game(9))
    with pytest.raises(ValueError, match="encoder schema mismatch"):
        restore_policy(meta, encoder=lambda ctx, config: resolve_factory("baseline")(ctx, {}))
    with pytest.raises(FileExistsError):
        train(players=6, iterations=1, games_per_iter=1, out=b)
    r = evaluate(b/"policy_latest.pt", seeds=1, opponent_checkpoint=a/"policy_latest.pt")
    assert r["encoder_schema"]["output_dim"] == 17
    assert r["opponent_encoder_schema"]["output_dim"] != 17
    assert r["total_games"] == 6
    assert sum(r["summary"][k]["matches"] + r["summary"][k]["truncated"]
               for k in r["summary"] if k.startswith("role:")) == 6


def test_bad_output_shape():
    context = context_for(make_game(6))
    p = create_model(resolve_factory("example-sequence"), context, {"dim":7})
    out = p.collate([{"seats":[1,2,3]}, {"seats":[2]}])
    logits, values = p(out)
    assert logits.shape == (2,context.num_actions) and values.shape == (2,)
    p.encoder.forward = lambda batch: torch.ones(2,8)
    with pytest.raises(ValueError, match="output_dim"):
        p(out)


def test_speech_gru_preserves_chronology_and_ignores_batch_padding():
    torch.manual_seed(81)
    context = context_for(make_game(6))
    model = create_model(resolve_factory("speech-gru"), context, {"dim": 8}, hidden=16)
    speeches = [{"seat": 1, "round": 1, "text": "我怀疑3号"},
                {"seat": 2, "round": 1, "text": "我支持3号"}]
    obs = observation(speeches, 0, "seer")
    obs = replace(obs, view={**obs.view, "round": 1, "players": [{"alive": True}] * 6})
    empty = model.prepare(replace(obs, public_speeches=()))
    forward = model.prepare(obs)
    backward = model.prepare(replace(obs, public_speeches=tuple(reversed(speeches))))
    with torch.no_grad():
        alone = model.encoder(model.collate([empty]))[0]
        mixed = model.encoder(model.collate([forward, empty, backward]))
    torch.testing.assert_close(alone, mixed[1])
    assert not torch.allclose(mixed[0], mixed[2])


def test_original_openspiel_baseline_registration_and_version():
    import pyspiel
    assert "python_werewolf_original" in pyspiel.registered_names()
    from werewolf_spiel.checkpoint import game_signature
    from engine import Rules
    g = make_game(12,rules=Rules(guard_can_self_guard=False))
    assert g.num_players() == 12
    assert game_signature(g)["rules"]["guard_can_self_guard"] is False


def test_original_llm_factory_uses_injected_public_backend(monkeypatch):
    import layers_llm
    from werewolf_spiel.language_adapter import build_language_encoder
    requests = []

    class MockOriginalClient:
        def __init__(self, model, temperature):
            self.model = model
            self.temperature = temperature

        def chat_messages(self, messages):
            requests.append(messages)
            return '{"events":[]}'

    monkeypatch.setattr(layers_llm, "OpenAICompatLlm", MockOriginalClient)
    monkeypatch.setenv("LLM_BASE_URL", "https://mock.invalid/v1")
    monkeypatch.setenv("LLM_API_KEY", "test-not-a-real-key")
    enc = build_language_encoder(context_for(make_game(6)), dict(
        backend="original-llm", model="test-model", embedding_dim=7,
        include_baseline=False))
    obs = observation([{"seat":1,"round":1,"text":"我怀疑3号"}],0,"wolf")
    a = enc.prepare(obs)
    b = enc.prepare(obs)
    np.testing.assert_allclose(a, b)
    assert len(requests) == 1 and enc.fallbacks == 0
    assert "我怀疑3号" in repr(requests) and "PRIVATE_MARKER" not in repr(requests)
    assert "test-model" in enc.schema()["language_encoder_version"]


def test_importable_encoder_factory():
    context = context_for(make_game(6))
    policy = create_model(resolve_factory("werewolf_spiel.encoder_examples:build_sequence"),
                          context, {"dim":23})
    assert policy.encoder.output_dim == 23
