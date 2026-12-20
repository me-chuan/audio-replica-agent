import unittest

from audio_replica.gpu_gate import UtilizationGate


class UtilizationGateTests(unittest.TestCase):
    def test_rolling_average_prunes_old_samples(self):
        gate = UtilizationGate(min_utilization_pct=50, window_sec=10)
        self.assertTrue(gate.observe(20, now=100))
        self.assertTrue(gate.observe(60, now=105))
        self.assertAlmostEqual(gate.rolling_average(now=106), 40.0)
        # Both samples expire once the window has advanced by 10 seconds.
        self.assertIsNone(gate.rolling_average(now=116))
        self.assertTrue(gate.observe(80, now=117))
        self.assertAlmostEqual(gate.rolling_average(now=117), 80.0)

    def test_gate_stops_only_after_full_idle_window_below_threshold(self):
        gate = UtilizationGate(min_utilization_pct=50, window_sec=120)
        for offset in range(0, 121, 10):
            gate.observe(10, now=1000 + offset)
        now = 1120
        self.assertFalse(gate.should_stop(now=now, idle_sec=119.9))
        self.assertTrue(gate.should_stop(now=now, idle_sec=120.0))

    def test_gate_does_not_stop_when_utilization_is_high(self):
        gate = UtilizationGate(min_utilization_pct=50, window_sec=60)
        for offset in range(0, 61, 10):
            gate.observe(65, now=2000 + offset)
        self.assertFalse(gate.should_stop(now=2060, idle_sec=60))

    def test_disabled_or_missing_samples_never_stop(self):
        disabled = UtilizationGate(enabled=False, window_sec=1)
        disabled.observe(0, now=1)
        self.assertFalse(disabled.should_stop(now=10, idle_sec=100))
        empty = UtilizationGate(min_utilization_pct=50, window_sec=1)
        self.assertFalse(empty.observe(None, now=1))
        self.assertIsNone(empty.rolling_average(now=1))
        self.assertFalse(empty.should_stop(now=10, idle_sec=100))

    def test_invalid_thresholds_rejected(self):
        with self.assertRaises(ValueError):
            UtilizationGate(min_utilization_pct=0)
        with self.assertRaises(ValueError):
            UtilizationGate(min_utilization_pct=101)
        with self.assertRaises(ValueError):
            UtilizationGate(window_sec=-1)


if __name__ == "__main__":
    unittest.main()
