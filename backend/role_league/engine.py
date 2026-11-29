"""Role engine adapters and seat-local agent creation.

Registry specs are immutable. Model objects may be reused for inference,
but the policy encoder contract prohibits private cross-seat mutable memory.
Each seat gets a fresh agent and random stream.
"""
from __future__ import annotations
from full_train.agents import RandomAgent, RuleAgent, Decision
from werewolf_spiel.checkpoint import load_policy
from werewolf_spiel.encoded_agent import EncodedAgent
from werewolf_spiel.heuristic_prior import HeuristicPrior
from werewolf_spiel.policy_encoder import resolve_device, context_for
from .registry import check_encoder, check_decoder, local_factory


class VisibleOnlyAgent:
    """Adapter for offline custom policies; no State/role table/other seat."""
    def __init__(self, agent):
        if not callable(getattr(agent, "decide", None)):
            raise TypeError("custom agent must implement decide(PlayerObservation)")
        self.agent = agent

    def decide(self, observation):
        action = self.agent.decide(observation)
        if type(action) is not int or action not in observation.legal_actions:
            raise ValueError("custom agent must return a legal integer action")
        return Decision(action), None


class RoleEngine:
    """One version implements bind(seed) and a deterministic decoder protocol."""
    def __init__(self, spec, model=None, *, factory=None, context=None, teacher_codec=None):
        self.spec = spec
        self.model = model
        self.factory = factory
        self.context = context
        self.teacher_codec = teacher_codec

    @property
    def decoder(self):
        return self.spec["decoder"]

    def bind(self, seed, *, training=False, greedy=False):
        kind = self.spec["kind"]
        if kind == "ppo":
            prior = HeuristicPrior.from_metadata(self.spec['policy_prior']) if 'policy_prior' in self.spec else None
            return EncodedAgent(self.model, training=training, greedy=greedy, seed=seed,
                                teacher_codec=self.teacher_codec, policy_prior=prior)
        if training:
            raise ValueError("rule/random engines do not collect PPO samples")
        if kind == "rule":
            return RuleAgent(seed)
        if kind == "random":
            return RandomAgent(seed)
        if kind == "custom":
            import copy
            agent = self.factory(self.context, copy.deepcopy(self.spec["engine_config"]),
                                 self.spec["role"], seed)
            return VisibleOnlyAgent(agent)
        raise ValueError(f"unknown role engine kind {kind}")


class EngineLoader:
    def __init__(self, registry, device="cpu"):
        self.registry = registry
        self.device = resolve_device(device)
        self.models = {}

    def load(self, version):
        spec = self.registry.get(version)
        return self.from_spec(spec)

    def from_spec(self, spec):
        model = None
        if check_decoder(spec["decoder"]) != spec.get("decoder_sha256"):
            raise ValueError("decoder source changed; register a new version")
        if spec["kind"] == "custom":
            fn, checksum = local_factory(spec["factory"])
            if checksum != spec["factory_sha256"]:
                raise ValueError("custom policy source changed; use versioned modules")
            return RoleEngine(spec, factory=fn, context=context_for(self.registry.game))
        if spec["kind"] == "ppo":
            key = spec["id"]
            if key not in self.models:
                check_encoder(spec["encoder"], spec["encoder_config"])
                _, model, _ = load_policy(self.registry.checkpoint_path(spec),
                                         game=self.registry.game, device=self.device)
                model.requires_grad_(False)
                self.models[key] = model
            model = self.models[key]
        return RoleEngine(spec, model)
