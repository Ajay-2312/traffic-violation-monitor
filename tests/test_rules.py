import unittest

from src.violation import ViolationChecker, crossing_time


def horizontal(y):
    return {"p1": {"x": 0.1, "y": y}, "p2": {"x": 0.9, "y": y}}


class RuleTests(unittest.TestCase):
    def test_stop_line_has_finite_extent_and_direction(self):
        gate = horizontal(0.5)
        self.assertIsNone(crossing_time((0.95, 0.6, 0), (0.95, 0.4, 1), gate, "bottom-to-top"))
        self.assertIsNone(crossing_time((0.5, 0.4, 0), (0.5, 0.6, 1), gate, "bottom-to-top"))
        self.assertAlmostEqual(crossing_time((0.5, 0.6, 0), (0.5, 0.4, 1), gate, "bottom-to-top"), 0.5)

    def test_tracks_can_emit_multiple_rules_only_once_each(self):
        checker = ViolationChecker(
            {**horizontal(0.5), "direction": "bottom-to-top"},
            speed={"entry": horizontal(0.7), "exit": horizontal(0.3), "distance_m": 20, "limit_kmh": 30},
            zone={"x1": 0.1, "x2": 0.9, "y1": 0.15, "y2": 0.4},
        )
        self.assertEqual(checker.check(1, (0.5, 0.8), 0, True), [])
        first = checker.check(1, (0.5, 0.45), 0.5, True)
        self.assertEqual([event.rule for event in first], ["red_light"])
        second = checker.check(1, (0.5, 0.2), 1, True)
        self.assertEqual([event.rule for event in second], ["speeding", "restricted_zone"])
        self.assertGreater(second[0].speed_kmh, 30)
        self.assertEqual(checker.check(1, (0.5, 0.18), 1.3, True), [])

    def test_no_red_event_on_first_detection_or_unconfirmed_red(self):
        checker = ViolationChecker({**horizontal(0.5), "direction": "bottom-to-top"})
        self.assertEqual(checker.check(1, (0.5, 0.4), 0, True), [])
        self.assertEqual(checker.check(1, (0.5, 0.6), 0.5, True), [])
        self.assertEqual(checker.check(1, (0.5, 0.4), 1, False), [])

    def test_speed_below_limit_is_not_reported(self):
        checker = ViolationChecker(
            {**horizontal(0.5), "direction": "bottom-to-top"},
            speed={"entry": horizontal(0.7), "exit": horizontal(0.3), "distance_m": 10, "limit_kmh": 60},
        )
        for t, y in enumerate((0.8, 0.6, 0.4, 0.2)):
            self.assertEqual(checker.check(1, (0.5, y), t, False), [])
