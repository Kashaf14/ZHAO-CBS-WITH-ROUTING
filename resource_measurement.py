"""Optional process-wide resource measurements, independent of optimization."""
from dataclasses import dataclass
import logging
import math

import psutil

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ResourceSnapshot:
    cpu_seconds: float | None = None
    rss_bytes: int | None = None


def capture_snapshot(process) -> ResourceSnapshot:
    """Sample CPU and RSS independently; either measurement may be unavailable."""
    if process is None:
        return ResourceSnapshot()

    cpu_seconds = rss_bytes = None
    try:
        times = process.cpu_times()
        cpu_seconds = times.user + times.system
    except Exception as exc:
        # Only instrumentation is best-effort, not the optimization itself.
        logger.warning("CPU sampling unavailable (%s)", type(exc).__name__)

    try:
        rss_bytes = process.memory_info().rss
    except Exception as exc:
        logger.warning("RSS sampling unavailable (%s)", type(exc).__name__)

    return ResourceSnapshot(cpu_seconds=cpu_seconds, rss_bytes=rss_bytes)


def resource_kpis(before: ResourceSnapshot, after: ResourceSnapshot) -> dict:
    """Calculate only observed KPIs; do not invent values for missing samples."""
    kpis = {}
    if before.cpu_seconds is not None and after.cpu_seconds is not None:
        cpu_time_ms = (after.cpu_seconds - before.cpu_seconds) * 1000
        if math.isfinite(cpu_time_ms) and cpu_time_ms >= 0:
            kpis["cpuTimeMs"] = cpu_time_ms
        else:
            logger.warning("CPU delta unavailable: invalid counter difference")

    if before.rss_bytes is not None:
        kpis["memoryBeforeBytes"] = before.rss_bytes
    if after.rss_bytes is not None:
        kpis["memoryAfterBytes"] = after.rss_bytes
    if before.rss_bytes is not None and after.rss_bytes is not None:
        kpis["memoryDeltaBytes"] = after.rss_bytes - before.rss_bytes

    return kpis


class ResourceMeasurement:
    """Capture the current process before and after a caller-defined workflow.

    Samples are process-wide, not per-thread or per-request attribution.
    The caller determines the measurement boundary and concurrency policy.
    """

    def __init__(self):
        try:
            self.process = psutil.Process()
        except Exception as exc:
            logger.warning("Process sampling unavailable (%s)", type(exc).__name__)
            self.process = None
        self.before = capture_snapshot(self.process)

    def finish(self) -> dict:
        return resource_kpis(self.before, capture_snapshot(self.process))
