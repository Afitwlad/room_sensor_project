"""Check the calibration against the true values the simulation knows.

The virtual sensors read a simulated room, so the real temperature, humidity, CO2 and
pressure are known at every step. This script runs the sensors without waiting, fits
the coefficients on the first part of the run and measures, on the rest, how far each
sensor is from the truth before and after calibration.

Run it from the project folder:
    python calibration_report.py               # 48 h: fit on 24 h, test on 24 h
    python calibration_report.py --hours 168   # one week

Results go to output/calibration/ (a text report and an HTML chart).
"""
import argparse
from datetime import datetime, timezone
from math import sqrt
from pathlib import Path
from statistics import fmean
import sys

from sensor_calibration import METHODS, calibrate_packets, describe, fit_calibration, value_of
from sensors.physics import SmartRoomPhysics
from sensors.virtual_nodes import virtual_sensor_generator


ROOT = Path(__file__).resolve().parent
OUTPUT_DIR = ROOT / "output" / "calibration"
START = datetime(2026, 12, 14, tzinfo=timezone.utc)
SENSORS = {"SHT45": 60, "SCD41": 60, "BME280": 300, "DS18B20": 300}
TRUTH = {
    ("indoor", "temperature_c"): "indoor_temp_c",
    ("indoor", "humidity_rh"): "indoor_rh",
    ("indoor", "co2_ppm"): "co2_ppm",
    ("outdoor", "temperature_c"): "outdoor_temp_c",
    ("outdoor", "humidity_rh"): "outdoor_rh",
    ("outdoor", "pressure_hpa"): "pressure_hpa",
}
UNITS = {"temperature_c": "°C", "humidity_rh": "%", "co2_ppm": "ppm", "pressure_hpa": "hPa"}
NAMES = {"temperature_c": "temperature", "humidity_rh": "humidity", "co2_ppm": "CO₂",
         "pressure_hpa": "pressure"}


class RecordingPhysics:
    """Wraps SmartRoomPhysics and remembers the true state of every step."""

    def __init__(self, physics: SmartRoomPhysics):
        self._physics = physics
        self.states = {}

    def __getattr__(self, name):
        return getattr(self._physics, name)

    def step(self, dt_seconds: float):
        state = self._physics.step(dt_seconds)
        self.states[state.timestamp.isoformat()] = state
        return state


def simulate(hours: float) -> tuple[list[dict], dict]:
    """Packets of the four sensors and the true state behind each (sensor, timestamp)."""
    packets, truth = [], {}
    for name, dt in SENSORS.items():
        physics = RecordingPhysics(SmartRoomPhysics(START))
        sensor = virtual_sensor_generator(name, physics, dt, real_time=False)
        for _ in range(int(hours * 3600 // dt)):
            packet = next(sensor)
            packets.append(packet)
            truth[packet["sensor_id"], packet["timestamp"]] = physics.states[packet["timestamp"]]
        sensor.close()
    packets.sort(key=lambda p: p["timestamp"])
    return packets, truth


def errors(packets: list[dict], truth: dict) -> dict:
    """{(sensor_id, field): [reading - truth, ...]} for every usable reading."""
    result = {}
    for packet in packets:
        state = truth[packet["sensor_id"], packet["timestamp"]]
        for (zone, field), attribute in TRUTH.items():
            if packet.get("zone") != zone:
                continue
            value = value_of(packet, field)
            if value is not None:
                result.setdefault((packet["sensor_id"], field), []).append(
                    value - getattr(state, attribute))
    return result


def score(differences: list[float]) -> dict:
    return {"bias": fmean(differences), "rmse": sqrt(fmean(d * d for d in differences)),
            "n": len(differences)}


def reference_rows(test: list[dict], truth: dict) -> list[str]:
    """How far the uncorrected reference sensors are from the truth."""
    raw = errors(test, truth)
    lines = []
    for sensor, field in (("indoor_sht45", "temperature_c"), ("indoor_sht45", "humidity_rh"),
                          ("outdoor_ds18b20", "temperature_c")):
        s = score(raw[sensor, field])
        lines.append(f"  {sensor:16} {field:14} bias={s['bias']:+.3f}  RMSE={s['rmse']:.3f}"
                     f"  [{UNITS[field]}]")
    return lines


def compare(test: list[dict], truth: dict, coefficients: dict) -> list[dict]:
    """Bias and RMSE against the truth, raw and calibrated, for every calibrated series."""
    raw = errors(test, truth)
    calibrated = errors(calibrate_packets(test, coefficients), truth)
    rows = []
    for sensor, fields in coefficients.items():
        for field in fields:
            rows.append({"sensor_id": sensor, "field": field,
                         "raw": score(raw[sensor, field]),
                         "calibrated": score(calibrated[sensor, field])})
    return rows


def build_report(hours: float, fits: dict, results: dict, references: list[str]) -> str:
    lines = ["CALIBRATION CHECK AGAINST THE SIMULATED TRUTH",
             f"{hours:g} h simulated from {START:%Y-%m-%d %H:%M} UTC: "
             f"coefficients fitted on the first half, scored on the second half.",
             "Error = reading - true value. Bias is the mean error; RMSE also counts noise.", "",
             "Reference sensors (not corrected; the others are corrected towards them):",
             *references, ""]
    for method in METHODS:
        lines += [describe(fits[method]), ""]
        lines.append(f"  {'sensor':16} {'field':14} {'bias raw':>10} {'bias cal':>10} "
                     f"{'RMSE raw':>10} {'RMSE cal':>10}  change")
        for row in results[method]:
            raw, cal = row["raw"], row["calibrated"]
            change = (cal["rmse"] - raw["rmse"]) / raw["rmse"] * 100 if raw["rmse"] else 0.0
            lines.append(f"  {row['sensor_id']:16} {row['field']:14} {raw['bias']:+10.3f} "
                         f"{cal['bias']:+10.3f} {raw['rmse']:10.3f} {cal['rmse']:10.3f}  "
                         f"{change:+5.0f} %  [{UNITS[row['field']]}]")
        lines.append("")
    return "\n".join(lines)


def build_figure(results: list[dict]):
    """Grouped bars: RMSE against the truth, raw and calibrated, per calibrated series."""
    from plotly.subplots import make_subplots

    titles = [f"{r['sensor_id'].split('_')[-1].upper()}<br>{NAMES[r['field']]}"
              for r in results]
    figure = make_subplots(rows=1, cols=len(results), subplot_titles=titles,
                           horizontal_spacing=0.1)
    for column, row in enumerate(results, start=1):
        unit = UNITS[row["field"]]
        values = [row["raw"]["rmse"], row["calibrated"]["rmse"]]
        figure.add_bar(x=["Raw", "Calibrated"], y=values, marker_color=["#9aa3ad", "#f47230"],
                       text=[f"{v:.3f} {unit}" for v in values], textposition="outside",
                       cliponaxis=False, showlegend=False,
                       hovertemplate="%{x} RMSE %{y:.3f} " + unit + "<extra></extra>",
                       row=1, col=column)
        figure.update_yaxes(title_text=f"RMSE ({unit})", rangemode="tozero",
                            range=[0, max(values) * 1.25], row=1, col=column)
    figure.update_layout(title="Error against the true value (RMSE, lower is better)",
                         template="plotly_white", height=420, bargap=0.35,
                         margin={"t": 130})
    return figure


def main(argv: list[str] | None = None) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--hours", type=float, default=48.0)
    args = parser.parse_args(argv)
    if args.hours < 2:
        raise SystemExit("Use at least 2 hours, so both halves have enough readings.")

    packets, truth = simulate(args.hours)
    middle = (START.timestamp() + args.hours * 3600 / 2)
    train = [p for p in packets if datetime.fromisoformat(p["timestamp"]).timestamp() < middle]
    test = [p for p in packets if datetime.fromisoformat(p["timestamp"]).timestamp() >= middle]

    fits = {m: fit_calibration(train, m) for m in METHODS}
    results = {m: compare(test, truth, fits[m]["coefficients"]) for m in METHODS}
    report = build_report(args.hours, fits, results, reference_rows(test, truth))

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUTPUT_DIR / "calibration_report.txt").write_text(report + "\n", encoding="utf-8")
    build_figure(results["offset"]).write_html(OUTPUT_DIR / "calibration_rmse.html",
                                             include_plotlyjs=True)
    print(report)
    print(f"Saved to {OUTPUT_DIR}")


if __name__ == "__main__":
    main()
