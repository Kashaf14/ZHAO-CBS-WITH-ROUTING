"""Deterministic tests for process resource measurement; not experiment data."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from resource_measurement import ResourceMeasurement, ResourceSnapshot, resource_kpis


def fake_process(cpu_times, rss_values):
    process = Mock()
    process.cpu_times.side_effect = [
        value if isinstance(value, Exception) else SimpleNamespace(user=value[0], system=value[1])
        for value in cpu_times
    ]
    process.memory_info.side_effect = [
        value if isinstance(value, Exception) else SimpleNamespace(rss=value)
        for value in rss_values
    ]
    return process


class ResourceMeasurementTests(unittest.TestCase):
    def test_cpu_user_and_system_and_signed_rss_delta(self):
        process = fake_process([(1.0, 2.0), (1.125, 2.25)], [4096, 3072])
        with patch("resource_measurement.psutil.Process", return_value=process):
            measurement = ResourceMeasurement()
            kpis = measurement.finish()
        self.assertEqual(kpis, {
            "cpuTimeMs": 375.0, "memoryBeforeBytes": 4096,
            "memoryAfterBytes": 3072, "memoryDeltaBytes": -1024,
        })
        self.assertEqual(process.cpu_times.call_count, 2)
        self.assertEqual(process.memory_info.call_count, 2)

    def test_zero_and_positive_delta_are_real_values(self):
        self.assertEqual(resource_kpis(ResourceSnapshot(1.0, 10), ResourceSnapshot(1.0, 10)), {
            "cpuTimeMs": 0.0, "memoryBeforeBytes": 10,
            "memoryAfterBytes": 10, "memoryDeltaBytes": 0,
        })
        self.assertEqual(resource_kpis(ResourceSnapshot(1.0, 10),
                                       ResourceSnapshot(1.5, 20))["memoryDeltaBytes"], 10)

    def test_cpu_failure_does_not_discard_rss(self):
        for cpu_times in ([(1, 1), OSError("unavailable")],
                          [OSError("unavailable"), (2, 2)]):
            with self.subTest(cpu_times=cpu_times):
                process = fake_process(cpu_times, [100, 150])
                with patch("resource_measurement.psutil.Process", return_value=process):
                    kpis = ResourceMeasurement().finish()
                self.assertEqual(kpis, {"memoryBeforeBytes": 100,
                                        "memoryAfterBytes": 150, "memoryDeltaBytes": 50})

    def test_rss_failure_does_not_discard_cpu_or_available_snapshot(self):
        for rss_values, expected in (
            ([100, OSError("unavailable")], {"memoryBeforeBytes": 100}),
            ([OSError("unavailable"), 150], {"memoryAfterBytes": 150}),
        ):
            with self.subTest(rss_values=rss_values):
                process = fake_process([(1, 1), (1.25, 1)], rss_values)
                with patch("resource_measurement.psutil.Process", return_value=process):
                    kpis = ResourceMeasurement().finish()
                self.assertEqual(kpis, {"cpuTimeMs": 250.0, **expected})

    def test_unavailable_process_omits_all_resource_kpis(self):
        with patch("resource_measurement.psutil.Process", side_effect=OSError("unavailable")):
            self.assertEqual(ResourceMeasurement().finish(), {})

    def test_invalid_cpu_delta_not_reported(self):
        self.assertEqual(resource_kpis(ResourceSnapshot(2.0), ResourceSnapshot(1.0)), {})
        self.assertEqual(resource_kpis(ResourceSnapshot(0.0), ResourceSnapshot(float("nan"))), {})


if __name__ == "__main__":
    unittest.main()
