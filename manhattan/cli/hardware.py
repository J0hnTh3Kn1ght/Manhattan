"""Read-only hardware readings for the status line: GPU, VRAM, RAM and CPU temperature.

Everything comes from /proc and /sys; nothing is executed, so the package keeps
its no-subprocess boundary. amdgpu publishes load, VRAM, power and every
temperature. NVIDIA's proprietary driver publishes none of it, so on such a
card only RAM and CPU appear. A reader returns None for what it cannot find;
nothing here raises.
"""

from __future__ import annotations

from os import readlink
from threading import Event, Lock, Thread
from time import monotonic
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from ..config import HardwareConfig

CPU_SENSORS = ("k10temp", "zenpower", "coretemp", "k8temp", "cpu_thermal")
CPU_LABELS = ("Tdie", "Tctl", "Package id 0")
GPU_LABELS = ("junction", "edge")

GIB = 1 << 30





@dataclass(frozen=True)
class Usage:
    used: int
    total: int

    @property
    def ratio(self) -> float:
        if self.total <= 0:
            return 0.0

        return min(max(self.used / self.total, 0.0), 1.0)



@dataclass(frozen=True)
class GpuReading:
    card: str
    driver: str
    busy: int | None = None
    #: Sensor label to °C, as hwmon names them (edge, junction, mem).
    temperatures: dict[str, float] = field(default_factory=dict)
    #: Sensor label to the driver's critical limit, for the sensors that publish one.
    limits: dict[str, float] = field(default_factory=dict)
    power: float | None = None
    power_cap: float | None = None
    vram: Usage | None = None

    @property
    def sensor(self) -> str | None:
        """The label the status line shows: junction first, since AMD throttles on it."""
        for label in GPU_LABELS:
            if label in self.temperatures:
                return label

        return max(self.temperatures, key=self.temperatures.__getitem__, default=None)



@dataclass(frozen=True)
class Snapshot:
    ram: Usage | None = None
    cpu_temperature: float | None = None
    cpu_limit: float | None = None
    gpu: GpuReading | None = None





# ----------------------------------------------------------------------
# Readers
# ----------------------------------------------------------------------



def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="ascii", errors="replace").strip()
    except OSError:
        return None



def _read_int(path: Path) -> int | None:
    text = _read(path)

    if text is None:
        return None

    try:
        return int(text)
    except ValueError:
        return None



def read_memory(root: Path) -> Usage | None:
    """RAM in use as the kernel counts it: total minus what is available."""
    text = _read(root / "proc" / "meminfo")

    if text is None:
        return None

    values: dict[str, int] = {}

    for line in text.splitlines():
        key, _, rest = line.partition(":")
        parts = rest.split()

        if parts and parts[0].isdigit():
            values[key] = int(parts[0]) * 1024

    total = values.get("MemTotal")
    available = values.get("MemAvailable")

    if not total or available is None:
        return None

    return Usage(total - available, total)



def _hwmon_temperatures(hwmon: Path, kind: str = "input") -> dict[str, float]:
    """``tempN_<kind>`` by sensor label, in °C: ``input`` for readings, ``crit`` for limits."""
    temperatures: dict[str, float] = {}

    for sensor in sorted(hwmon.glob(f"temp*_{kind}")):
        value = _read_int(sensor)

        if value is None:
            continue

        prefix = sensor.name.removesuffix(f"_{kind}")
        label = _read(hwmon / f"{prefix}_label") or prefix
        temperatures[label] = value / 1000

    return temperatures



def read_cpu_temperature(root: Path) -> tuple[float | None, float | None]:
    """The package temperature and its critical limit; k10temp publishes no limit."""
    for hwmon in sorted((root / "sys" / "class" / "hwmon").glob("hwmon*")):
        if _read(hwmon / "name") not in CPU_SENSORS:
            continue

        temperatures = _hwmon_temperatures(hwmon)

        if not temperatures:
            continue

        label = next((label for label in CPU_LABELS if label in temperatures), max(temperatures, key=temperatures.__getitem__))

        return temperatures[label], _hwmon_temperatures(hwmon, "crit").get(label)

    return None, None



def _read_drm_gpu(card: Path) -> GpuReading | None:
    """amdgpu publishes everything; other drivers usually only temperatures."""
    device = card / "device"

    try:
        driver = Path(readlink(device / "driver")).name
    except OSError:
        driver = "gpu"

    busy = _read_int(device / "gpu_busy_percent")
    total = _read_int(device / "mem_info_vram_total")
    used = _read_int(device / "mem_info_vram_used")
    vram = Usage(used, total) if total and used is not None else None

    temperatures: dict[str, float] = {}
    limits: dict[str, float] = {}
    power: float | None = None
    power_cap: float | None = None

    for hwmon in sorted((device / "hwmon").glob("hwmon*")):
        temperatures.update(_hwmon_temperatures(hwmon))
        limits.update(_hwmon_temperatures(hwmon, "crit"))

        # Microwatts. Older kernels have only power1_average, newer ones may have only power1_input.
        microwatts = _read_int(hwmon / "power1_average")

        if microwatts is None:
            microwatts = _read_int(hwmon / "power1_input")

        if microwatts is not None:
            power = microwatts / 1_000_000

        cap = _read_int(hwmon / "power1_cap")

        if cap:
            power_cap = cap / 1_000_000

    if busy is None and vram is None and not temperatures:
        return None

    return GpuReading(card=card.name, driver=driver, busy=busy, temperatures=temperatures, limits=limits, power=power, power_cap=power_cap, vram=vram)



def read_gpu(root: Path) -> GpuReading | None:
    readings: list[GpuReading] = []

    for card in sorted((root / "sys" / "class" / "drm").glob("card*")):
        # card0-DP-1 and friends are connectors, not devices.
        if "-" in card.name:
            continue

        reading = _read_drm_gpu(card)

        if reading is not None:
            readings.append(reading)
        # NVIDIA's proprietary driver publishes nothing; the integrated GPU beside it
        # would be shown as the one running the model.
        elif _read(card / "device" / "vendor") == "0x10de":
            return None

    # A discrete card beside an integrated one: the model lives on the bigger one.
    return max(readings, key=lambda reading: reading.vram.total if reading.vram else 0, default=None)



def read_snapshot(root: Path = Path("/")) -> Snapshot:
    cpu_temperature, cpu_limit = read_cpu_temperature(root)
    return Snapshot(ram=read_memory(root), cpu_temperature=cpu_temperature, cpu_limit=cpu_limit, gpu=read_gpu(root))





# ----------------------------------------------------------------------
# Sampling
# ----------------------------------------------------------------------



class HardwareMonitor:
    """Samples in a daemon thread, so reading never happens on the prompt's render path.

    The thread starts on the first request and stops reading once nobody has
    asked for a while, so a disabled monitor costs nothing.
    """

    def __init__(self, interval: Callable[[], float], reader: Callable[[], Snapshot] = read_snapshot) -> None:
        self._interval = interval
        self._reader = reader
        self._latest: Snapshot | None = None
        self._sampled_at = float("-inf")
        self._requested = 0.0
        self._thread: Thread | None = None
        self._lock = Lock()
        self._stop = Event()

    def snapshot(self) -> Snapshot:
        now = monotonic()
        self._requested = now

        with self._lock:
            # The first request, or the first after the thread went idle: read in the
            # caller, so an old reading is never shown as the current one.
            if now - self._sampled_at > 2 * self.interval():
                self._refresh()

            if self._thread is None:
                self._thread = Thread(target=self._run, name="manhattan-hardware", daemon=True)
                self._thread.start()

        return self._latest or Snapshot()

    def close(self) -> None:
        self._stop.set()

    def interval(self) -> float:
        try:
            return max(float(self._interval()), 0.5)
        except Exception:  # noqa: BLE001
            return 2.0

    def _refresh(self) -> None:
        try:
            self._latest = self._reader()
        except Exception:  # noqa: BLE001
            self._latest = Snapshot()

        self._sampled_at = monotonic()

    def _run(self) -> None:
        while not self._stop.wait(interval := self.interval()):
            # Nobody asked for a while: the bars are off or the session is idle.
            if monotonic() - self._requested > max(10.0, 3 * interval):
                continue

            self._refresh()





# ----------------------------------------------------------------------
# Formatting
#
# Segments are (level, text) pairs; each front-end maps the level to its own
# style. Levels: "label", "bar", "value", "warn", "hot".
# ----------------------------------------------------------------------

Segment = tuple[str, str]



def bar(ratio: float, width: int) -> str:
    filled = round(min(max(ratio, 0.0), 1.0) * width)
    return "█" * filled + "░" * (width - filled)



def _level(value: float, warn: float, hot: float, normal: str) -> str:
    if value >= hot:
        return "hot"

    if value >= warn:
        return "warn"

    return normal



def _temperature_level(value: float, limit: float | None, warn: float, hot: float, auto: bool) -> str:
    """Yellow 20 °C and red 10 °C below the sensor's critical limit, or the configured levels without one."""
    if auto and limit:
        warn, hot = limit - 20, limit - 10

    return _level(value, warn, hot, "value")



def _usage(label: str, usage: Usage, width: int, settings: HardwareConfig) -> list[Segment]:
    return [
        ("label", f"{label} "),
        (_level(usage.ratio * 100, settings.usage_warn, settings.usage_hot, "bar"), bar(usage.ratio, width)),
        ("value", f" {usage.used / GIB:.1f}/{usage.total / GIB:.1f}G"),
    ]



def _gpu(gpu: GpuReading, width: int, settings: HardwareConfig) -> list[Segment]:
    segments: list[Segment] = [("label", "GPU ")]

    if gpu.busy is not None:
        level = _level(gpu.busy, settings.usage_warn, settings.usage_hot, "bar")
        segments += [(level, bar(gpu.busy / 100, width)), ("value", f" {gpu.busy:>3}% ")]

    sensor = gpu.sensor

    if sensor is not None:
        temperature = gpu.temperatures[sensor]
        level = _temperature_level(temperature, gpu.limits.get(sensor), settings.gpu_warn, settings.gpu_hot, settings.auto_levels)
        segments.append((level, f"{temperature:.0f}°C"))

    if gpu.power is not None:
        segments.append(("value", f" {gpu.power:.0f}W"))

    return segments



def _groups(snapshot: Snapshot, width: int, settings: HardwareConfig) -> list[list[Segment]]:
    groups: list[list[Segment]] = []
    gpu = snapshot.gpu

    if gpu is not None:
        groups.append(_gpu(gpu, width, settings))

        if gpu.vram is not None:
            groups.append(_usage("VRAM", gpu.vram, width, settings))

    if snapshot.ram is not None:
        groups.append(_usage("RAM", snapshot.ram, width, settings))

    if snapshot.cpu_temperature is not None:
        level = _temperature_level(snapshot.cpu_temperature, snapshot.cpu_limit, settings.cpu_warn, settings.cpu_hot, settings.auto_levels)
        groups.append([("label", "CPU "), (level, f"{snapshot.cpu_temperature:.0f}°C")])

    return groups



def status_segments(snapshot: Snapshot, columns: int, settings: HardwareConfig) -> list[Segment]:
    """One line that fits ``columns``: bars shrink first, then groups drop from the right."""
    separator: Segment = ("value", "   ")
    bar_widths = range(16, 3, -1)

    count = len(_groups(snapshot, bar_widths[-1], settings))

    while count > 0:
        for width in bar_widths:
            groups = _groups(snapshot, width, settings)[:count]
            segments: list[Segment] = []

            for index, group in enumerate(groups):
                if index:
                    segments.append(separator)

                segments.extend(group)

            if sum(len(text) for _, text in segments) <= columns:
                return segments

        count -= 1

    return []



def _amount(usage: Usage) -> str:
    return f"{bar(usage.ratio, 20)} {usage.used / GIB:.2f} / {usage.total / GIB:.2f} GiB"



def detail_rows(snapshot: Snapshot) -> list[tuple[str, str]]:
    """Two-column rows for /hardware."""
    rows: list[tuple[str, str]] = []
    gpu = snapshot.gpu

    if gpu is None:
        rows.append(("GPU", "not found"))
    else:
        rows.append(("GPU", f"{gpu.card} ({gpu.driver})"))

        if gpu.busy is not None:
            rows.append(("Load", f"{bar(gpu.busy / 100, 20)} {gpu.busy}%"))

        for label, value in gpu.temperatures.items():
            limit = gpu.limits.get(label)
            rows.append((f"Temp {label}", f"{value:.0f}°C" + (f" (critical {limit:.0f}°C)" if limit else "")))

        if gpu.power is not None:
            cap = f" / {gpu.power_cap:.0f} W cap" if gpu.power_cap else ""
            rows.append(("Power", f"{gpu.power:.0f} W{cap}"))

        if gpu.vram is not None:
            rows.append(("VRAM", _amount(gpu.vram)))

    if snapshot.ram is not None:
        rows.append(("RAM", _amount(snapshot.ram)))

    if snapshot.cpu_temperature is None:
        rows.append(("CPU temp", "not found"))
    else:
        limit = f" (critical {snapshot.cpu_limit:.0f}°C)" if snapshot.cpu_limit else ""
        rows.append(("CPU temp", f"{snapshot.cpu_temperature:.0f}°C{limit}"))

    return rows
