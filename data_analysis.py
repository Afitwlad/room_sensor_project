"""Data analysis of the room sensor telemetry (SHT45, SCD41, BME280, DS18B20).

It answers five questions:
  1. What does each sensor measure on average, and how much does it vary?
  2. Are the sensors reliable? (dropouts and unusual readings)
  3. Do two sensors in the same place agree with each other?
  4. How are the variables related? (correlations)
  5. Is the air in the room healthy? (CO2 levels)

How to run it, from the project folder:
    pip install matplotlib
    python data_analysis.py                               # 48 h of simulated data, takes seconds
    python data_analysis.py --hours 168                   # one week instead
    python data_analysis.py --file data/live_stream.jsonl # data recorded by sensors.virtual_nodes

Results (a text report and a figure) are written to analysis_results/.
The existing project code is only imported, never modified.
"""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
from math import isfinite
from pathlib import Path
from statistics import StatisticsError, correlation, fmean, median

import matplotlib

matplotlib.use("Agg")  # Save the figure to a file; no window is needed.
import matplotlib.dates as mdates
import matplotlib.pyplot as plt

from analysis import extended_summary
from sensors.physics import SmartRoomPhysics
from sensors.virtual_nodes import virtual_sensor_generator


VARIABLES = {
    "temperature_c": ("Temperature", "°C"),
    "humidity_rh": ("Relative humidity", "%"),
    "dew_point_c": ("Dew point", "°C"),
    "co2_ppm": ("CO2", "ppm"),
    "pressure_hpa": ("Pressure", "hPa"),
}
# Sampling period in seconds of each sensor, as defined in sensors/virtual_nodes.py
SENSORS = {"SHT45": 60, "SCD41": 60, "BME280": 300, "DS18B20": 300}
CO2_LIMIT_PPM = 1000  # Common guideline value for good indoor air quality.
OUTPUT_DIR = Path(__file__).resolve().parent / "analysis_results"


# ---------------------------------------------------------------- getting the data

def simulate(hours: float) -> list[dict]:
    """Run the team's virtual sensors without waiting. Same input, same output."""
    start = datetime(2026, 12, 14, tzinfo=timezone.utc)
    packets = []
    for name, dt in SENSORS.items():
        sensor = virtual_sensor_generator(name, SmartRoomPhysics(start), dt, real_time=False)
        for _ in range(int(hours * 3600 // dt)):
            packets.append(next(sensor))
        sensor.close()
    return sorted(packets, key=lambda p: p["timestamp"])


def load(path: Path) -> list[dict]:
    """Read packets recorded in a JSON Lines file (one JSON object per line)."""
    packets = []
    with path.open(encoding="utf-8") as stream:
        for number, line in enumerate(stream, start=1):
            if not line.strip():
                continue
            try:
                packet = json.loads(line)
                datetime.fromisoformat(packet["timestamp"])
                packet["sensor_id"]
            except (ValueError, KeyError, TypeError) as error:
                raise SystemExit(f"{path}, line {number}: invalid sensor packet ({error!r})")
            packets.append(packet)
    return sorted(packets, key=lambda p: datetime.fromisoformat(p["timestamp"]))


def split_series(packets: list[dict]) -> dict:
    """Group valid values as {(sensor_id, variable): [(time, value), ...]}."""
    series = defaultdict(list)
    for packet in packets:
        time = datetime.fromisoformat(packet["timestamp"])
        for variable in VARIABLES:
            value = packet.get(variable)
            if isinstance(value, (int, float)) and isfinite(value):
                series[packet["sensor_id"], variable].append((time, value))
    return dict(series)


# ---------------------------------------------------------------- the analyses

def find_unusual(values: list[float], half_window: int = 5, threshold: float = 5.0) -> list[int]:
    """Hampel filter: flag points that are very far from the median of their neighbours.

    The median and the MAD (median absolute deviation) are used instead of the mean
    and the standard deviation, because one big outlier barely changes them.
    """
    flagged = []
    for i, value in enumerate(values):
        neighbours = values[max(0, i - half_window): i + half_window + 1]
        if len(neighbours) < 5:
            continue
        centre = median(neighbours)
        mad = median(abs(x - centre) for x in neighbours)
        if mad > 0 and abs(value - centre) > threshold * 1.4826 * mad:
            flagged.append(i)
    return flagged


def paired(series: dict, first: tuple, second: tuple) -> tuple[list, list]:
    """Return the values of two series at the timestamps that both of them share."""
    a, b = dict(series.get(first, [])), dict(series.get(second, []))
    common = sorted(a.keys() & b.keys())
    return [a[t] for t in common], [b[t] for t in common]


def pearson(x: list[float], y: list[float]):
    """Pearson correlation, or None if it is undefined (too few points, constant data)."""
    try:
        return correlation(x, y)
    except StatisticsError:
        return None


def build_report(packets: list[dict], series: dict) -> str:
    lines = ["ROOM SENSOR DATA ANALYSIS",
             f"{len(packets)} packets from {packets[0]['timestamp']} to {packets[-1]['timestamp']}"]

    lines += ["", "1. DESCRIPTIVE STATISTICS"]
    for (sensor, variable), points in sorted(series.items()):
        label, unit = VARIABLES[variable]
        s = extended_summary([value for _, value in points])  # reuses the project's function
        sd = "n/a" if s["sample_sd"] is None else f"{s['sample_sd']:.2f}"
        lines.append(f"  {sensor:16} {label:18} n={s['count']:5}  mean={s['mean']:8.2f}  "
                     f"median={s['median']:8.2f}  min={s['minimum']:8.2f}  "
                     f"max={s['maximum']:8.2f}  sd={sd:>6}  [{unit}]")

    lines += ["", "2. RELIABILITY"]
    for sensor in sorted({p["sensor_id"] for p in packets}):
        own = [p for p in packets if p["sensor_id"] == sensor]
        dropped = sum(p.get("status") == "DROPOUT" for p in own)
        lines.append(f"  {sensor:16} {dropped:3} dropouts out of {len(own):5} packets "
                     f"({100 * dropped / len(own):.2f} %)")
    lines.append("  Unusual readings (Hampel filter; can be faults OR real events "
                 "such as opening a window):")
    for (sensor, variable), points in sorted(series.items()):
        count = len(find_unusual([value for _, value in points]))
        lines.append(f"    {sensor:16} {VARIABLES[variable][0]:18} {count:4} of {len(points)}")

    lines += ["", "3. SENSOR AGREEMENT"]
    comparisons = [
        ("Indoor temperature, SHT45 vs SCD41", "indoor_sht45", "indoor_scd41", "temperature_c"),
        ("Indoor humidity, SHT45 vs SCD41", "indoor_sht45", "indoor_scd41", "humidity_rh"),
        ("Outdoor temperature, BME280 vs DS18B20", "outdoor_bme280", "outdoor_ds18b20", "temperature_c"),
    ]
    for title, one, two, variable in comparisons:
        x, y = paired(series, (one, variable), (two, variable))
        unit = VARIABLES[variable][1]
        if x:
            error = fmean(abs(a - b) for a, b in zip(x, y))
            lines.append(f"  {title}: mean absolute difference {error:.2f} {unit} ({len(x)} pairs)")
        else:
            lines.append(f"  {title}: no simultaneous readings")

    lines += ["", "4. CORRELATIONS (-1 = opposite, 0 = no linear relation, +1 = together)"]
    relations = [
        ("Indoor temperature vs indoor humidity", ("indoor_sht45", "temperature_c"), ("indoor_sht45", "humidity_rh")),
        ("Indoor CO2 vs indoor humidity", ("indoor_scd41", "co2_ppm"), ("indoor_scd41", "humidity_rh")),
        ("Outdoor temperature vs outdoor humidity", ("outdoor_bme280", "temperature_c"), ("outdoor_bme280", "humidity_rh")),
        ("Outdoor temperature vs pressure", ("outdoor_bme280", "temperature_c"), ("outdoor_bme280", "pressure_hpa")),
    ]
    for title, first, second in relations:
        r = pearson(*paired(series, first, second))
        lines.append(f"  {title}: " + ("not enough data" if r is None else f"r = {r:+.2f}"))

    lines += ["", "5. AIR QUALITY"]
    co2 = [value for _, value in series.get(("indoor_scd41", "co2_ppm"), [])]
    if co2:
        above = 100 * sum(value > CO2_LIMIT_PPM for value in co2) / len(co2)
        lines.append(f"  CO2 above {CO2_LIMIT_PPM} ppm in {above:.1f} % of the readings "
                     f"(peak {max(co2):.0f} ppm)")
    else:
        lines.append("  No CO2 readings")
    return "\n".join(lines)


# ---------------------------------------------------------------- the figure

def make_figure(series: dict, path: Path) -> None:
    fig, axes = plt.subplots(2, 2, figsize=(14, 8), layout="constrained")
    fig.suptitle("Room sensor data analysis", fontsize=15, fontweight="bold")

    def line(ax, sensor, variable, label, color):
        points = series.get((sensor, variable))
        if points:
            times, values = zip(*points)
            ax.plot(times, values, label=label, color=color, linewidth=1.3,
                    marker="o" if len(points) < 30 else None)

    ax = axes[0, 0]
    line(ax, "indoor_sht45", "temperature_c", "Indoor (SHT45)", "#e34948")
    line(ax, "outdoor_bme280", "temperature_c", "Outdoor (BME280)", "#2a78d6")
    ax.set(title="Indoor vs outdoor temperature", ylabel="°C")

    ax = axes[0, 1]
    line(ax, "indoor_sht45", "humidity_rh", "Indoor (SHT45)", "#e34948")
    line(ax, "outdoor_bme280", "humidity_rh", "Outdoor (BME280)", "#2a78d6")
    ax.set(title="Indoor vs outdoor humidity", ylabel="% RH")

    ax = axes[1, 0]
    line(ax, "indoor_scd41", "co2_ppm", "CO2 (SCD41)", "#4a3aa7")
    ax.axhline(CO2_LIMIT_PPM, color="#666666", linestyle="--", linewidth=1,
               label=f"Guideline: {CO2_LIMIT_PPM} ppm")
    ax.set(title="Indoor air quality", ylabel="ppm")

    for ax in (axes[0, 0], axes[0, 1], axes[1, 0]):
        locator = mdates.AutoDateLocator()
        ax.xaxis.set_major_locator(locator)
        ax.xaxis.set_major_formatter(mdates.ConciseDateFormatter(locator))

    ax = axes[1, 1]
    x, y = paired(series, ("indoor_sht45", "temperature_c"), ("indoor_sht45", "humidity_rh"))
    ax.scatter(x, y, s=10, alpha=0.35, color="#e34948")
    r = pearson(x, y)
    ax.set(title="Indoor temperature vs humidity" + ("" if r is None else f"  (r = {r:+.2f})"),
           xlabel="Temperature (°C)", ylabel="% RH")

    for ax in axes.flat:
        ax.grid(alpha=0.25)
        if ax.get_legend_handles_labels()[0]:
            ax.legend(fontsize=8)
    fig.savefig(path, dpi=150)
    plt.close(fig)


def main() -> None:
    parser = argparse.ArgumentParser(description="Analyse the room sensor telemetry.")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--file", type=Path, help="JSONL file recorded by sensors.virtual_nodes")
    source.add_argument("--hours", type=float, default=48, help="hours to simulate (default: 48)")
    args = parser.parse_args()

    if args.file:
        if not args.file.is_file():
            raise SystemExit(f"File not found: {args.file}")
        packets = load(args.file)
    else:
        if not (isfinite(args.hours) and args.hours > 0):
            raise SystemExit("--hours must be a positive number.")
        packets = simulate(args.hours)
    if not packets:
        raise SystemExit("There are no packets to analyse.")

    series = split_series(packets)
    report = build_report(packets, series)
    print(report)

    OUTPUT_DIR.mkdir(exist_ok=True)
    (OUTPUT_DIR / ".gitignore").write_text("*\n", encoding="utf-8")  # keep results out of git
    (OUTPUT_DIR / "report.txt").write_text(report + "\n", encoding="utf-8")
    make_figure(series, OUTPUT_DIR / "figures.png")
    print(f"\nSaved report and figures in: {OUTPUT_DIR}")


if __name__ == "__main__":
    main()
