"""IR smoke tests; supply TEST stub in PYTHONPATH when original backend absent."""
import unittest
from gameir_mvp.werewolf import build_ir, SPEC


class IRTests(unittest.TestCase):
    def test_compile_validate(self):
        ir = build_ir()
        self.assertEqual(ir.spec.num_actions, 19)
        self.assertEqual(ir.spec.obs_size, 94)

    def test_clone_and_command(self):
        ir = build_ir()
        x = ir.new_state(wolf_seat=1)
        y = x.clone()
        pid = y.current_player()
        legal = y.legal_actions(pid)
        y.apply_action(y._game.codec.KILL_PASS)
        self.assertEqual(x._game.g.phase.value, "night")
        self.assertNotEqual(x._game.g.phase.value, y._game.g.phase.value)

    def test_information_hides_wolf(self):
        ir = build_ir()
        a, b = ir.new_state(wolf_seat=1), ir.new_state(wolf_seat=2)
        self.assertEqual(a.observation(0), b.observation(0))
        self.assertEqual(a.information_state(0), b.information_state(0))

    def test_native_and_spiel_state(self):
        import pyspiel
        from gameir_mvp import openspiel_adapter  # noqa
        ir = build_ir()
        a = ir.new_state(wolf_seat=1)
        game = pyspiel.load_game(SPEC.name)
        b = game.new_initial_state()
        b.apply_action(1)  # chance selects wolf seat
        import numpy as np
        np.testing.assert_allclose(a.observation(0), b.observation_tensor(0), atol=1e-6)
        self.assertEqual(a.legal_actions(1), b.legal_actions())


if __name__ == '__main__':
    unittest.main()
