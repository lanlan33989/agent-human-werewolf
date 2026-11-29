"""A REAL engine.Game bridge for a deliberately limited four-seat smoke game.

Rules in this prototype: one wolf, three villagers; speech (pass/accuse/defend),
secret ballot including self-vote and abstention, wolf night kill or no-kill,
original engine's standard runoff/exile/terminal rules, fixed speech order,
no special-role windows, and no last-words phase. This is *NOT* make_board(0, 4)
and NOT the full ranked_v1 game. The goal is to validate adapters and learning.
"""
from __future__ import annotations
import copy
import json
import random
from .actions import ActionCodec
from .language import TemplateDecoder, RuleEncoder
from .features import LanguageFeatureStore


class Werewolf4Bridge:
    N = 4

    def __init__(self, wolf_seat: int, max_rounds: int = 5, seed: int = 0):
        if wolf_seat not in range(self.N):
            raise ValueError("invalid wolf_seat")
        from engine import Board, Game, Role, Rules  # from the original backend
        self.codec = ActionCodec(self.N)
        self.max_rounds = max_rounds
        self.truncated = False
        self.public_events: list[dict] = []
        self.my_decisions: list[tuple[int, str, int]] = []
        self.decoder = TemplateDecoder()
        self.encoder = RuleEncoder()
        self.language_features = LanguageFeatureStore(dim=16)
        # Original Game(seed) shuffles its role list. Invert that known shuffle
        # so the EXPLICIT OpenSpiel deal node, not hidden Python RNG, sets roles.
        permutation = list(range(self.N))
        random.Random(seed).shuffle(permutation)
        supplied_roles = [Role.VILLAGER] * self.N
        supplied_roles[permutation[wolf_seat]] = Role.WOLF
        board = Board(key="symbolic4_mvp", label="4人:1狼3民(研究用)",
                      roles=supplied_roles, lives=1)
        self.g = Game(board, kinds=["ai"] * self.N, seed=seed,
                      rules=Rules(tie_vote_rule="no_exile", speech_mode="rotation"))
        self.g.start()
        if self.g.players[wolf_seat].role is not Role.WOLF:
            raise AssertionError("explicit chance deal did not match Game role assignment")
        self._advance()

    def clone(self) -> "Werewolf4Bridge":
        return copy.deepcopy(self)

    def is_terminal(self) -> bool:
        return self.truncated or self.g.winner in ("good", "wolf")

    def current_actor(self) -> int | None:
        if self.is_terminal():
            return None
        phase = self.g.phase.value
        if phase == "night":
            return next(p.seat for p in self.g.alive if p.role.is_wolf)
        if phase == "discuss":
            return self.g.current_speaker()
        if phase == "vote":
            return next((s for s in self.g.vote_order
                         if self.g.can_vote(s) and s not in self.g.votes), None)
        raise AssertionError(f"bridge stopped on automatic phase {phase}")

    def _advance(self) -> None:
        """Auto-advance only phase boundaries; never silently choose player actions."""
        for _ in range(30):
            if self.is_terminal():
                return
            if self.g.round > self.max_rounds:
                self.truncated = True
                return
            phase = self.g.phase.value
            if phase == "night":
                return   # controlled wolf makes a kill decision
            if phase == "dawn":
                # Ranked MVP freezes public speaking order; live rules randomly
                # choose it. This is a documented rule variant, not a silent leak.
                first = min(p.seat for p in self.g.alive)
                self.g.open_discuss(start_seat=first)
                continue
            if phase == "discuss":
                if self.g.current_speaker() is not None:
                    return
                self.g.open_vote()
                continue
            if phase == "vote":
                if self.current_actor() is not None:
                    return
                before = self.g.runoff_stage
                self.g.resolve_vote()
                if self.g.phase.value == "discuss":
                    # runoff_stage=1; candidates now get a public speaking turn
                    continue
                if self.g.phase.value == "ended":
                    return
                continue
            if phase == "exile":
                # The research ruleset skips the optional last-words presentation.
                # The engine's exile and victory rules are unchanged.
                self.g.next_night()
                continue
            if phase == "ended":
                return
            raise NotImplementedError("MVP cannot yet handle phase=" + phase)
        raise RuntimeError("automatic transition did not converge")

    def legal_actions(self, player: int) -> list[int]:
        if self.is_terminal() or player != self.current_actor():
            return []
        g, c = self.g, self.codec
        alive = [p.seat for p in g.alive]
        if g.phase.value == "night":
            # Engine supports self-kill; preserve that instead of changing rules.
            return [c.KILL_BASE + s for s in alive] + [c.KILL_PASS]
        if g.phase.value == "discuss":
            other = [s for s in alive if s != player]
            return ([c.SPEAK_PASS] + [c.ACCUSE_BASE + s for s in other]
                    + [c.DEFEND_BASE + s for s in other])
        if g.phase.value == "vote":
            if g.runoff_stage == 2:
                eligible = [s for s in g.runoff_candidates if g.player(s).alive]
            else:
                eligible = alive  # self-vote is legal in the source Game
            return [c.VOTE_BASE + s for s in eligible] + [c.ABSTAIN]
        raise AssertionError("unreachable")

    def apply(self, player: int, action: int) -> None:
        if action not in self.legal_actions(player):
            raise ValueError(f"illegal action player={player} action={action}")
        g, c = self.g, self.codec
        phase = g.phase.value
        if phase == "night":
            g.wolf_agree_kill(c.kill_target(action))
            self.my_decisions.append((player, phase, action))
            g.resolve_night()
        elif phase == "discuss":
            plan = c.speech(action)
            text = self.decoder.render(plan, g.get_view_for(player))
            g.log_speech(player, text)
            source_id = f"round:{g.round}:speech:{len(self.public_events)}"
            encoded = self.encoder.encode(player, text, source_id, self.N)
            self.language_features.add(player, text, source_id, encoded)
            self.public_events.append({"kind": plan.intent, "target": plan.target,
                                       "speaker": player, "round": g.round,
                                       "source_id": source_id, "text": text,
                                       "events": encoded["events"]})
            self.my_decisions.append((player, phase, action))
            g.end_speech()
        elif phase == "vote":
            g.cast_vote(player, c.vote_target(action))
            self.my_decisions.append((player, phase, action))
        else:
            raise AssertionError(phase)
        self._advance()

    def returns(self) -> list[float]:
        if not self.is_terminal() or self.truncated:
            return [0.0] * self.N
        # Shared team rewards; thus this 4-person game is general-sum.
        return [1.0 if ("wolf" if p.role.is_wolf else "good") == self.g.winner
                else -1.0 for p in self.g.players]

    def observation(self, player: int) -> list[float]:
        """No access to roles of other players, pending ballot, or the RNG seed."""
        view = self.g.get_view_for(player)
        c = self.codec
        phase = view["phase"]
        vec = [min(view["round"] / self.max_rounds, 1.0),
               float(view["role"] == "wolf"), float(view["role"] == "villager")]
        vec += [float(phase == x) for x in ("night", "discuss", "vote")]
        vec += [float(player == s) for s in range(self.N)]
        vec += [float(row["alive"]) for row in view["players"]]
        for kind in ("accuse", "defend"):
            cnt = [0.] * self.N
            for ev in self.public_events:
                if ev["kind"] == kind and ev["target"] is not None:
                    cnt[ev["target"]] += 1.
            vec += [min(1., x / 4.) for x in cnt]
        vote_count = [0.] * self.N
        for rec in view.get("vote_patterns", []):
            for target in rec.get("votes", {}).values():
                if isinstance(target, int) and 0 <= target < self.N:
                    vote_count[target] += 1.
        vec += [min(1., x / 4.) for x in vote_count]
        own_count = [0.] * self.N
        for rec in view.get("my_votes", []):
            target = rec.get("target")
            if isinstance(target, int) and 0 <= target < self.N:
                own_count[target] += 1.
        vec += [min(1., x / 4.) for x in own_count]
        # A separate language channel: pooled, deterministic, public-only
        # embeddings from the symbolic speech renderer. Production replaces
        # hash_embedding with externally precomputed encoder embeddings; never
        # call an LLM while OpenSpiel explores a hypothetical state.
        vec += self.language_features.tensor(self.N)
        assert len(vec) == 6 + 6 * self.N + 16 * self.N
        return vec

    def information_state(self, player: int) -> str:
        """Lossless visible event text + private player view; NO other player roles.

        We deliberately do not declare this compressed numeric observation to be
        a perfect-recall information-state tensor. CFR can use this full string.
        """
        view = self.g.get_view_for(player)
        public_speeches = list(self.g.speeches)
        own_actions = [(phase, code) for who, phase, code in self.my_decisions
                       if who == player]
        own_pending_vote = self.g.votes.get(player) if self.g.phase.value == "vote" else None
        return json.dumps({"view": view, "public_speeches": public_speeches,
                           "own_actions": own_actions,
                           "own_pending_vote": own_pending_vote},
                          sort_keys=True, ensure_ascii=False, default=str)
