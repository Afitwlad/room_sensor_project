"""Fit calibration coefficients for the virtual sensors from a co-located reference.

Two sensors in the same place should read the same value. Each pair below compares a
sensor with the reference sensor of its zone at the timestamps both of them share,
drops the pairs that disagree far more than usual, and fits

    reference = scale * sensor + offset

The default method, "offset", keeps scale = 1 and takes the median difference. A full
line ("line") needs readings over a wide range: with a few hours of data the noise of
the sensor flattens the fitted slope (8 h of data gave 0.92 for the BME280).

The coefficients are applied with the team's ``calibration.calibrate_value``, so
the formula is the one ``run.py`` already uses; only the numbers are now measured
instead of written by hand. Nothing from Rayhan's ``sensors`` package is imported.

The Dash dashboard fits and applies the coefficients on the live stream as it reads it.
This script does the same once and saves the coefficients, from the project folder:
    python sensor_calibration.py        # data/live_stream.jsonl
"""
import argparse
from dataclasses import dataclass
import json
from math import isfinite, log
from pathlib import Path
from statistics import StatisticsError, linear_regression, median
import sys

from calibration import calibrate_value
from visualization.data import keep_latest_run, parse_packet


ROOT = Path(__file__).resolve().parent
DEFAULT_DATA = ROOT / "data" / "live_stream.jsonl"
DEFAULT_OUTPUT = ROOT / "output" / "calibration" / "calibration_live.json"


@dataclass(frozen=True)
class CalibrationPair:
    """One sensor, the reference it is corrected towards, and the field compared."""
    sensor_id: str
    reference_id: str
    field: str


PAIRS = (
    CalibrationPair("indoor_scd41", "indoor_sht45", "temperature_c"),
    CalibrationPair("indoor_scd41", "indoor_sht45", "humidity_rh"),
    CalibrationPair("outdoor_bme280", "outdoor_ds18b20", "temperature_c"),
)
METHODS = ("offset", "line")
MIN_PAIRS = 10
OUTLIER_THRESHOLD = 5.0


def dew_point(temperature_c: float, humidity_rh: float) -> float:
    """Magnus formula with the constants of sensors/physics.py.

    Written out here so the dashboard can recalculate it without importing the
    simulation; a check compares both.
    """
    rh = max(1.0, min(100.0, humidity_rh))
    gamma = log(rh / 100.0) + (17.62 * temperature_c) / (243.12 + temperature_c)
    return (243.12 * gamma) / (17.62 - gamma)


def value_of(packet: dict, field: str) -> float | None:
    """A usable number from one packet, or None for dropouts and missing values."""
    if packet.get("status", "OK") != "OK":
        return None
    value = packet.get(field)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        return None
    return float(value)


def paired_values(packets: list[dict], pair: CalibrationPair) -> list[tuple[float, float]]:
    """(sensor value, reference value) at every timestamp where both are usable.

    Raw packets carry "timestamp"; packets parsed by the dashboard carry "time".
    """
    sensor, reference = {}, {}
    for packet in packets:
        value = value_of(packet, pair.field)
        if value is None:
            continue
        if packet.get("sensor_id") == pair.sensor_id:
            sensor[packet.get("timestamp", packet.get("time"))] = value
        elif packet.get("sensor_id") == pair.reference_id:
            reference[packet.get("timestamp", packet.get("time"))] = value
    return [(sensor[t], reference[t]) for t in sorted(sensor.keys() & reference.keys())]


def drop_outliers(pairs: list[tuple[float, float]],
                  threshold: float = OUTLIER_THRESHOLD) -> list[tuple[float, float]]:
    """Keep the pairs whose difference is close to the typical difference.

    The median and the MAD are used because one wild reading barely moves them.
    """
    if len(pairs) < 3:
        return list(pairs)
    differences = [reference - sensor for sensor, reference in pairs]
    centre = median(differences)
    mad = median(abs(d - centre) for d in differences)
    if mad == 0:
        return list(pairs)
    limit = threshold * 1.4826 * mad
    return [p for p, d in zip(pairs, differences) if abs(d - centre) <= limit]


def fit_pair(pairs: list[tuple[float, float]], method: str = "offset",
             min_pairs: int = MIN_PAIRS) -> dict:
    """Fit scale and offset; "offset" keeps scale at 1 and uses the median difference."""
    if method not in METHODS:
        raise ValueError(f"Unknown method {method!r}; use one of {METHODS}.")
    kept = drop_outliers(pairs)
    if len(kept) < min_pairs:
        raise ValueError(f"Need at least {min_pairs} matching readings, got {len(kept)}.")
    if method == "offset":
        scale, offset = 1.0, median(reference - sensor for sensor, reference in kept)
    else:
        try:
            scale, offset = linear_regression([s for s, _ in kept], [r for _, r in kept])
        except StatisticsError as error:
            raise ValueError(f"Cannot fit a line: {error}") from error
    return {"scale": round(scale, 6), "offset": round(offset, 6),
            "pairs": len(kept), "dropped": len(pairs) - len(kept)}


def fit_calibration(packets: list[dict], method: str = "offset",
                    pairs: tuple[CalibrationPair, ...] = PAIRS) -> dict:
    """Coefficients as {sensor_id: {field: {...}}}; pairs without enough data are skipped."""
    coefficients, skipped = {}, []
    for pair in pairs:
        matched = paired_values(packets, pair)
        try:
            fitted = fit_pair(matched, method)
        except ValueError as error:
            skipped.append({"sensor_id": pair.sensor_id, "field": pair.field,
                            "pairs": len(matched), "reason": str(error)})
            continue
        fitted["reference"] = pair.reference_id
        coefficients.setdefault(pair.sensor_id, {})[pair.field] = fitted
    return {"method": method, "coefficients": coefficients, "skipped": skipped}


def calibrate_packet(packet: dict, coefficients: dict) -> dict:
    """A corrected copy of one packet; the dew point is recomputed from the new values."""
    corrected = packet.copy()
    fields = coefficients.get(packet.get("sensor_id"), {})
    changed = False
    for field, c in fields.items():
        value = value_of(packet, field)
        if value is None:
            continue
        new = calibrate_value(value, c["scale"], c["offset"])
        if field == "humidity_rh":
            new = min(100.0, max(0.0, new))
        corrected[field] = round(new, 4)
        changed = True
    if changed:
        t, rh = value_of(corrected, "temperature_c"), value_of(corrected, "humidity_rh")
        if t is not None and rh is not None and rh > 0:
            corrected["dew_point_c"] = round(dew_point(t, rh), 2)
        corrected["calibrated"] = True
    return corrected


def calibrate_packets(packets: list[dict], coefficients: dict) -> list[dict]:
    return [calibrate_packet(packet, coefficients) for packet in packets]


def load_packets(path: Path) -> list[dict]:
    """Packets from a JSON Lines file; blank and broken lines are skipped."""
    packets = []
    with Path(path).open(encoding="utf-8") as stream:
        for line in stream:
            try:
                packet = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(packet, dict) and "timestamp" in packet and "sensor_id" in packet:
                packets.append(packet)
    return packets


def latest_run(packets: list[dict]) -> list[dict]:
    """The packets of the newest sensor run, read the same way as the dashboard.

    The stream file keeps every run, and a restarted generator starts its clock
    again, so two runs can share timestamps; pairing across them would compare
    two different simulated rooms. Packets the dashboard rejects are left out.
    """
    parsed = []
    for packet in packets:
        try:
            parsed.append(parse_packet(packet))
        except ValueError:
            continue
    return keep_latest_run(parsed)


def save_calibration(result: dict, path: Path, source: str) -> None:
    document = {"source": source, **result}
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")


def load_coefficients(path: Path) -> dict:
    """The {sensor_id: {field: {"scale", "offset", ...}}} part of a saved file."""
    document = json.loads(Path(path).read_text(encoding="utf-8"))
    coefficients = document.get("coefficients")
    if not isinstance(coefficients, dict):
        raise ValueError(f"{path} has no 'coefficients' object.")
    for sensor, fields in coefficients.items():
        for field, c in fields.items():
            for key in ("scale", "offset"):
                if not isinstance(c.get(key), (int, float)) or not isfinite(c[key]):
                    raise ValueError(f"{sensor}.{field}.{key} must be a finite number.")
    return coefficients


def describe(result: dict) -> str:
    lines = [f"Calibration ({result['method']}): reference = scale * sensor + offset"]
    for sensor, fields in result["coefficients"].items():
        for field, c in fields.items():
            lines.append(f"  {sensor:16} {field:14} scale={c['scale']:.4f}  "
                         f"offset={c['offset']:+.3f}  vs {c['reference']}  "
                         f"({c['pairs']} pairs, {c['dropped']} dropped)")
    for s in result["skipped"]:
        lines.append(f"  {s['sensor_id']:16} {s['field']:14} skipped: {s['reason']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--file", type=Path, default=DEFAULT_DATA)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--method", choices=METHODS, default="offset")
    args = parser.parse_args(argv)

    if not args.file.is_file():
        raise SystemExit(f"Data file not found: {args.file}\n"
                         "Start the sensors first: python -m sensors.virtual_nodes")
    packets = latest_run(load_packets(args.file))
    if not packets:
        raise SystemExit(f"No sensor packets in {args.file}")
    print(f"Latest sensor run: {packets[0]['time']:%Y-%m-%d %H:%M} to "
          f"{packets[-1]['time']:%Y-%m-%d %H:%M} UTC, {len(packets)} packets")
    result = fit_calibration(packets, args.method)
    try:
        source = args.file.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        source = args.file.name
    save_calibration(result, args.out, source)
    print(describe(result))
    print(f"Saved to {args.out}")


if __name__ == "__main__":
    main()
