"""Runs the real repository's engine.Game in the four-seat training adapter."""
import json
import random
from .bridge import Werewolf4Bridge
from .language import RuleEncoder, StructuredLLMEncoder, TemplateDecoder, ControlledLLMDecoder
from .protocol import SpeechPlan


def run():
    rng = random.Random(42)
    for i in range(20):
        b = Werewolf4Bridge(wolf_seat=i % 4)
        c = b.clone()
        assert b.information_state(0) == c.information_state(0)
        steps = 0
        while not b.is_terminal():
            seat = b.current_actor()
            act = rng.choice(b.legal_actions(seat))
            b.apply(seat, act)
            steps += 1
            assert steps < 250
        assert b.g.winner in ("wolf", "good", None)
    encoder = RuleEncoder()
    output = encoder.encode(1, "我怀疑3号，但我支持2号。", "r1_s2", 4)
    assert [(e.kind, e.target) for e in output["events"]] == [("accuse", 2), ("defend", 1)]
    plan = SpeechPlan("accuse", 2)
    sentence = TemplateDecoder().render(plan, {"seat": 1})
    assert any(e.target == 2 for e in encoder.encode(1, sentence, "out", 4)["events"])
    print("PASS: 20 native games, clone, structured encoder, deterministic decoder")


if __name__ == "__main__":
    run()
