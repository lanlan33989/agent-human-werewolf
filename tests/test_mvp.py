"""Run with test stubs OR with the source repository engine and installed pyspiel."""
import unittest
from spiel_mvp.bridge import Werewolf4Bridge
from spiel_mvp.language import RuleEncoder, StructuredLLMEncoder, TemplateDecoder
from spiel_mvp.features import LanguageFeatureStore
from spiel_mvp.protocol import SpeechPlan


class SmokeTests(unittest.TestCase):
    def test_private_role_isolation(self):
        # Seat 0 has identical legitimate observations across alternate worlds.
        a, b = Werewolf4Bridge(1), Werewolf4Bridge(2)
        self.assertEqual(a.observation(0), b.observation(0))
        self.assertEqual(a.information_state(0), b.information_state(0))

    def test_clone_is_independent(self):
        a = Werewolf4Bridge(1)
        b = a.clone()
        b.apply(b.current_actor(), b.codec.KILL_PASS)
        self.assertEqual(a.g.phase.value, "night")
        self.assertNotEqual(b.g.phase.value, a.g.phase.value)

    def test_private_ballots_not_in_observation(self):
        b = Werewolf4Bridge(1)
        b.apply(1, b.codec.KILL_PASS)
        while b.g.phase.value == "discuss":
            actor = b.current_actor()
            b.apply(actor, b.codec.SPEAK_PASS)
        self.assertEqual(b.g.phase.value, "vote")
        voter = b.current_actor()
        other = next(s for s in range(4) if s != voter)
        before = b.observation(other)
        b.apply(voter, b.codec.VOTE_BASE + other)
        after = b.observation(other)
        self.assertEqual(before, after)

    def test_language_channels(self):
        e = RuleEncoder()
        events = e.encode(0, "我不怀疑3号，但支持2号。", "src1", 4)["events"]
        self.assertEqual([(x.kind, x.target) for x in events],
                         [("deny", 2), ("defend", 1)])
        store = LanguageFeatureStore(dim=16)
        datum = e.encode(0, "我怀疑3号。", "src2", 4)
        store.add(0, datum["raw_text"], "src2", datum)
        self.assertEqual(len(store.tensor(4)), 64)
        with self.assertRaises(ValueError):
            store.add(0, datum["raw_text"], "src2", datum)
        text = TemplateDecoder().render(SpeechPlan("accuse", 2), {"seat": 0})
        self.assertIn("3号", text)

    def test_llm_encoder_drops_fabricated_quote(self):
        fn = lambda messages: ('{"events":[{"kind":"accuse",'
                               '"target":2,"quote":"这里没有的文字",'
                               '"confidence":0.99}]}')
        result = StructuredLLMEncoder(fn).encode(0, "我怀疑3号。", "s", 4)
        self.assertEqual(result["events"], [])


if __name__ == "__main__":
    unittest.main()
