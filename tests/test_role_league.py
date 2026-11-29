"""Real pyspiel/PyTorch integration tests; synthetic gate mathematics only."""
import json
import random
from collections import Counter

import pytest
import torch

from full_train.actions import Command
from full_train.env import HEADLESS_PROTOCOL
from full_train.speech import render_speech
from role_league.registry import EngineRegistry
from role_league.engine import EngineLoader
from role_league.matchmaking import deal_roles, lineup_for, run_match
from role_league.manager import (
    CONTEXTS, train_candidate, evaluate_candidate, paired_summary, promotion_gate,
)
from werewolf_spiel.policy_input import player_observation
from werewolf_spiel.game import make_game


@pytest.mark.parametrize("players", [6, 9, 12, 15])
def test_board_role_registry_and_mixed_match(tmp_path, players):
    repo = EngineRegistry.initialize(tmp_path, players)
    game = repo.game
    assert set(repo.roles) == {r.value for r in game.board.roles}
    for role in repo.roles:
        repo.register(role, kind="random", decoder="template-v2")
    loader = EngineLoader(repo)
    roles = deal_roles(game, 1000 + players)
    assert Counter(roles) == Counter(r.value for r in game.board.roles)
    lineup = lineup_for(roles, repo.snapshot(), loader, random.Random(3), "history")
    assert {e.decoder for e in lineup} == {"template-v2"}
    result = run_match(game, seed=1000 + players, roles=roles, lineup=lineup)
    assert not result["truncated"]
    assert set(result["rewards"]) == {-1., 1.}
    assert result["winner"] in {"wolf", "good"}
    wrong = next(r for r in repo.roles if r != roles[0])
    lineup[0] = loader.load(repo.champion(wrong))
    with pytest.raises(ValueError, match="role"):
        run_match(game, seed=1000 + players, roles=roles, lineup=lineup)


@pytest.mark.parametrize("decoder", ["template-v2", "intent-zh-v1", "concise-zh-v1", "dialogue-zh-v1"])
def test_decoder_commits_and_state_replay(decoder):
    game = make_game(6, speech_decoders=[decoder] * 6)
    state = game.new_initial_state()
    for _ in range(game.max_game_length()):
        if state.is_chance_node():
            action = state.chance_outcomes()[0][0]
        elif state.is_terminal():
            pytest.fail("no speech encountered")
        else:
            obs = player_observation(state, state.current_player())
            options = [a for a, kind, _ in obs.legal_commands if kind == "accuse"]
            if options:
                action = options[0]
                speaker = obs.player
                cmd = game.codec.decode(action)
                expected = render_speech(decoder, cmd, speaker,
                                         game.num_players(), game.codec.claim_roles)
                previous = len(state._env.g.speeches)
                state.apply_action(action)
                assert len(state._env.g.speeches) == previous + 1
                assert state._env.g.speeches[-1]["text"] == expected
                copy_state = state.clone()
                assert copy_state._env.g.speeches == state._env.g.speeches
                for seat in range(game.num_players()):
                    assert copy_state.information_state_string(seat) == state.information_state_string(seat)
                if not state.is_terminal() and not state.is_chance_node():
                    next_obs = player_observation(state, state.current_player())
                    assert next_obs.public_speeches[-1]["text"] == expected
                return
            # Prefer explicit skip/pass/confirm; avoid random endless revising.
            action = next((a for a, k, _ in obs.legal_commands if k in {"skip", "pass", "confirm"}),
                          obs.legal_actions[0])
        state.apply_action(action)
    pytest.fail("no speech")


def test_targeted_real_training_and_version_pairing(tmp_path):
    registry = EngineRegistry.initialize(tmp_path, 6)
    train = train_candidate(registry, "seer", encoder="speech-gru",
                            encoder_config={"dim": 32}, decoder="intent-zh-v1", network="residual-v1",
                            hidden=32, iterations=2, games_per_iter=3,
                            ppo_epochs=1, batch_size=64)
    assert train["candidate"] == "seer:v2"
    assert train["metrics"]["weights_changed"] and train["metrics"]["encoder_weights_changed"]
    assert registry.champion("seer") == "seer:v1"
    logs = json.loads((tmp_path / train["metrics"]["run"] / "training_log.json").read_text())
    assert all(set(x["samples_by_role"]) == {"seer"} for x in logs)
    assert all(g["roles"][g["targets"][0]] == "seer" for x in logs for g in x["games"])
    spec = registry.get("seer:v2")
    assert spec["network"] == "residual-v1"
    assert registry.checkpoint_path(spec).is_file()
    from werewolf_spiel.checkpoint import game_from_checkpoint, read_checkpoint
    checkpoint = read_checkpoint(registry.checkpoint_path(spec))
    assert checkpoint["game_signature"].pop("headless_protocol") == HEADLESS_PROTOCOL
    with pytest.raises(ValueError, match="different Headless protocol"):
        game_from_checkpoint(checkpoint)
    old = tmp_path / "old-protocol.pt"
    torch.save(checkpoint, old)
    with pytest.raises(ValueError, match="incompatible game/action"):
        registry.register("seer", kind="ppo", checkpoint=old)
    reloaded = EngineRegistry(tmp_path)
    assert EngineLoader(reloaded).load("seer:v2").model.network == "residual-v1"
    report = evaluate_candidate(reloaded, "seer:v2", pairs=4, promote=True, seed=803)
    assert report["summaries"]["single"]["valid_pairs"] == 4
    assert not report["gate"]["passed"] and not report["promoted"]
    assert reloaded.champion("seer") == "seer:v1"
    assert len(report["games"]) == 4
    for row in report["games"]:
        for i, (a, b) in enumerate(zip(row["baseline_lineup"], row["candidate_lineup"])):
            assert (a != b) == (i in row["targets"])
        assert all(row["roles"][i] == "seer" for i in row["targets"])
    assert json.loads((tmp_path / report["report"]).read_text()) == report
    # Registered immutable weights are integrity checked.
    with reloaded.checkpoint_path(spec).open("ab") as f:
        f.write(b"tampered")
    with pytest.raises(ValueError, match="checksum"):
        EngineLoader(reloaded).load("seer:v2")


def test_belief_auxiliary_updates_and_saved_scenarios_replay(tmp_path):
    from role_league.comparison import compare_versions

    registry = EngineRegistry.initialize(tmp_path, 6)
    train = train_candidate(registry, 'seer', encoder='belief-attention-v1',
                            encoder_config={'dim': 16}, belief_coef=.1, count_coef=.02,
                            imitation_coef=.2,
                            hidden=16, iterations=1, games_per_iter=3, ppo_epochs=1)
    assert train['metrics']['encoder_weights_changed']
    rows = json.loads((tmp_path / train['metrics']['run'] / 'training_log.json').read_text())
    assert 0 < rows[0]['belief_nll'] and rows[0]['belief_brier'] >= 0
    assert rows[0]['imitation_loss'] > 0
    ids = [registry.champion('seer'), train['candidate']]
    first = compare_versions(registry, ids, pairs=4, seed=8904)
    new = registry.register('seer', kind='random', decoder='concise-zh-v1')
    second = compare_versions(registry, [*ids, new], scenario_file=tmp_path / first['scenario_file'])
    assert first['comparisons'][0] == second['comparisons'][0]
    assert [row['id'] for row in first['outcomes']] == [row['id'] for row in second['outcomes']]
    assert json.loads((tmp_path / first['scenario_file']).read_text()) == json.loads(
        (tmp_path / second['scenario_file']).read_text())


def test_multi_seat_pair_and_custom_factory(tmp_path):
    registry = EngineRegistry.initialize(tmp_path, 6)
    name = registry.register("wolf", kind="custom",
                             factory="role_league.examples:build_policy",
                             decoder="role_league.examples:render_plan")
    report = evaluate_candidate(registry, name, pairs=4, seed=13, promote=True)
    assert set(report["summaries"]) == {"single", "all"}
    assert sum(x["valid_pairs"] for x in report["summaries"].values()) == 8
    assert not report["promoted"]
    for row in report["games"]:
        assert len(row["targets"]) == (2 if row["scope"] == "all" else 1)
        assert all(row["roles"][i] == "wolf" for i in row["targets"])


def test_identical_versions_score_zero(tmp_path):
    registry = EngineRegistry.initialize(tmp_path, 6)
    name = registry.register("villager", kind="rule")
    report = evaluate_candidate(registry, name, pairs=4, seed=712)
    assert not report["gate"]["passed"]
    for stats in report["summaries"].values():
        assert stats["valid_pairs"] == 4
        assert stats["delta"] == 0
        assert stats["ci95"] == [0., 0.]


def test_gate_statistics_and_promotion_registry(tmp_path):
    def rows(wins=True):
        return [{"context": CONTEXTS[i % len(CONTEXTS)], "truncated": False,
                 "baseline_win": 0, "candidate_win": int(wins and i % 3 != 0)}
                for i in range(240)]
    positive = paired_summary(rows(), resamples=300)
    assert promotion_gate({"single": positive})["passed"]
    assert not promotion_gate({"single": paired_summary(rows(False), resamples=300)})["passed"]
    damaged = rows()
    damaged[0]["truncated"] = True
    assert not promotion_gate({"single": paired_summary(damaged, resamples=300)})["passed"]
    registry = EngineRegistry.initialize(tmp_path, 6)
    candidate = registry.register("seer", kind="rule")
    report = tmp_path / "synthetic-gate-fixture.json"
    report.write_text("{}")
    snapshot = registry.snapshot()
    with pytest.raises(ValueError, match="gate"):
        registry._promote(candidate, registry.champion("seer"), snapshot, report, passed=False)
    # This is a unit test of atomic champion bookkeeping, not claimed game strength.
    registry._promote(candidate, registry.champion("seer"), snapshot, report, passed=True)
    loaded = EngineRegistry(tmp_path)
    assert loaded.champion("seer") == candidate
    assert loaded.champion("wolf") == "wolf:v1"
    assert loaded.get("seer:v1")["version"] == 1
    assert loaded.data["releases"][0]["champions"]["seer"] == "seer:v1"
    with pytest.raises(ValueError, match="changed"):
        loaded._promote(candidate, "seer:v1", snapshot, report, passed=True)


def test_llm_disabled_and_wrong_role_rejected(tmp_path):
    registry = EngineRegistry.initialize(tmp_path, 6)
    with pytest.raises(ValueError, match="LLM"):
        train_candidate(registry, "seer", encoder="language-v2",
                        encoder_config={"backend": "original-llm"})
    with pytest.raises(ValueError, match="absent"):
        registry.register("guard", kind="rule")
    with pytest.raises(ValueError, match="deterministic decoder"):
        registry.register("seer", kind="rule", decoder="online-llm")
