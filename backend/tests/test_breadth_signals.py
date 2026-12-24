import unittest

from app.services.breadth_signals import HORIZONS, _direction, _episodes


class BreadthSignalDirectionTest(unittest.TestCase):
    def test_overall_lean_needs_return_and_win_rate(self):
        self.assertEqual(_direction([(1.0, 10), (1.0, 8), (1.0, 6)]), ("up", HORIZONS))
        self.assertEqual(_direction([(-1.2, -15), (-2.0, -25), (-2.5, -25)]), ("down", HORIZONS))
        self.assertEqual(_direction([(1.0, 1), (1.0, 1), (1.0, 1)]), ("flat", ()))

    def test_single_horizon_lean_is_named(self):
        self.assertEqual(_direction([(1.2, 15), (-0.1, -3), (0.2, -2)]), ("up", (5,)))

    def test_opposite_horizons_are_mixed(self):
        self.assertEqual(_direction([(1.0, 10), (0.0, 0), (-1.0, -10)]), ("mixed", ()))

    def test_episodes_split_on_gaps_longer_than_a_week(self):
        sample = [{"i": i} for i in (1, 2, 3, 10, 11, 30)]
        self.assertEqual(_episodes(sample), 3)


if __name__ == "__main__":
    unittest.main()
