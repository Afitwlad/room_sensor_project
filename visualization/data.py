"""Dash dashboard data: read the virtual-sensor stream and prepare plain tables.

This module has no Dash dependency and NEVER starts acquisition: it only reads
the JSON Lines file that `python -m sensors.virtual_nodes` appends to.

A series is identified by (room, sensor_id, metric). The virtual sensors use a
`zone` ("indoor"/"outdoor") instead of a room name, so the zone is the room here.
"""
from datetime import datetime, timezone
import json
from math import isfinite
import os
from pathlib import Path

import pandas as pd

from analysis import basic_summary
from trend_analysis import linear_trend, moving_average

ROOT = Path(__file__).resolve().parent.parent
LIVE_STREAM = ROOT / "data" / "live_stream.jsonl"
DEMO_STREAM = ROOT / "data" / "virtual_demo.jsonl"

# Only the end of the growing archive is read: ~2 MB is ~8000 packets (~2 days).
MAX_TAIL_BYTES = 2 * 1024 * 1024

PACKET_FIELDS = ("timestamp", "sensor_id", "model", "zone", "temperature_c",
                 "humidity_rh", "dew_point_c", "co2_ppm", "pressure_hpa", "status")
ZONES = ("indoor", "outdoor")
STATUSES = ("OK", "DROPOUT")

# Packet field -> (metric, unit). Units follow the data contract; CO2 is new.
METRICS = {
    "temperature_c": ("temperature", "C"),
    "humidity_rh": ("humidity", "%"),
    "dew_point_c": ("dew_point", "C"),
    "co2_ppm": ("co2", "ppm"),
    "pressure_hpa": ("pressure", "hPa"),
}
LONG_COLUMNS = ["time", "room", "sensor_id", "model", "metric", "value", "unit", "status"]

# Comfort zone (both ends included), as in the previous dashboard.
COMFORT_TEMPERATURE = (20.0, 24.0)  # °C
COMFORT_HUMIDITY = (40.0, 60.0)     # % relative humidity

# Indoor air quality bands for CO2 (ppm): below 800 good, up to 1200 moderate.
CO2_GOOD_BELOW = 800.0
CO2_POOR_ABOVE = 1200.0

# Sampling period of each virtual sensor (sensors/virtual_nodes.py), in seconds.
INTERVALS = {"indoor_sht45": 60, "indoor_scd41": 60, "outdoor_bme280": 300,
             "outdoor_ds18b20": 300}

# The stream file is "live" while it keeps being modified.
LIVE_AFTER_SECONDS = 15.0

# Ventilation advisor: CO2 trend over the last minutes.
RATE_MINUTES = 15

# Trends tab: every measured series of the four sensors, and the smoothing choices.
TREND_SERIES = {
    "indoor_sht45|temperature": "Indoor temperature · SHT45",
    "indoor_sht45|humidity": "Indoor humidity · SHT45",
    "indoor_scd41|co2": "CO₂ · SCD41",
    "outdoor_bme280|temperature": "Outdoor temperature · BME280",
    "outdoor_bme280|humidity": "Outdoor humidity · BME280",
    "outdoor_bme280|pressure": "Pressure · BME280",
    "outdoor_ds18b20|temperature": "Outdoor temperature · DS18B20 probe",
}
SMOOTHING = (5, 15, 30)  # Readings in the moving average.

# Barometric tendency: change over 3 h; below 1 hPa counts as steady.
PRESSURE_HOURS = 3
STEADY_HPA = 1.0


# ---------- Reading ----------

def _number_or_none(value, name: str):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise ValueError(f"{name} must be a finite number or null.")
    return float(value)


def parse_packet(raw: dict) -> dict:
    """Validate one sensor packet; return a new dict with an aware UTC datetime."""
    if not isinstance(raw, dict):
        raise ValueError("Each packet must be a JSON object.")
    missing = set(PACKET_FIELDS) - raw.keys()
    if missing:
        raise ValueError(f"Missing packet fields: {sorted(missing)}")
    for name in ("timestamp", "sensor_id", "model"):
        if not isinstance(raw[name], str) or not raw[name].strip():
            raise ValueError(f"{name} must be non-empty text.")
    time = datetime.fromisoformat(raw["timestamp"])
    if time.utcoffset() is None:
        raise ValueError("timestamp must include a timezone.")
    if raw["zone"] not in ZONES:
        raise ValueError(f"Unknown zone: {raw['zone']!r}")
    if raw["status"] not in STATUSES:
        raise ValueError(f"Unknown status: {raw['status']!r}")
    values = {field: _number_or_none(raw[field], field) for field in METRICS}
    present = [v for v in values.values() if v is not None]
    if raw["status"] == "DROPOUT" and present:
        raise ValueError("A DROPOUT packet must not carry measurements.")
    if raw["status"] == "OK" and not present:
        raise ValueError("An OK packet must carry at least one measurement.")
    return {"time": time.astimezone(timezone.utc), "sensor_id": raw["sensor_id"].strip(),
            "model": raw["model"].strip(), "zone": raw["zone"], "status": raw["status"],
            **values}


def read_stream_tail(path: Path, max_bytes: int = MAX_TAIL_BYTES) -> list[dict]:
    """Read and validate only the last `max_bytes` of a JSON Lines stream.

    The first line of the tail may be cut in half, and the last line may still
    be being written, so both are skipped. Any other invalid line is an error,
    never silently dropped. The file is opened read-only and never cached.
    """
    with Path(path).open("rb") as stream:
        size = stream.seek(0, os.SEEK_END)
        start = max(0, size - max_bytes)
        stream.seek(start)
        content = stream.read(size - start)
    lines = content.split(b"\n")
    if start > 0:
        lines = lines[1:]
    lines = lines[:-1]  # Text after the final newline is incomplete (or empty).
    packets = []
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            packets.append(parse_packet(json.loads(line.decode("utf-8"))))
        except (ValueError, UnicodeDecodeError) as error:
            raise ValueError(f"{Path(path).name}: tail line {number}: {error}") from error
    return packets


def keep_latest_run(packets: list[dict]) -> list[dict]:
    """Keep the packets of the last generator run.

    Within one run the merged stream never goes back in time. When the
    generator is restarted it appends a new run whose clock starts again, so
    a step backwards marks the start of a newer run.
    """
    start = 0
    for index in range(1, len(packets)):
        if packets[index]["time"] < packets[index - 1]["time"]:
            start = index
    return packets[start:]


# ---------- Tables ----------

def sensor_label(sensor_id: str) -> str:
    """indoor_sht45 -> SHT45."""
    return sensor_id.split("_")[-1].upper()


def to_long(packets: list[dict]) -> pd.DataFrame:
    """One row per (time, room, sensor_id, metric).

    A DROPOUT becomes a temperature row with a missing value, so the line on the
    chart shows a real gap instead of joining the readings on each side.
    """
    rows = []
    for packet in packets:
        common = {"time": packet["time"], "room": packet["zone"],
                  "sensor_id": packet["sensor_id"], "model": packet["model"],
                  "status": packet["status"]}
        if packet["status"] == "DROPOUT":
            rows.append({**common, "metric": "temperature", "value": float("nan"), "unit": "C"})
            continue
        for field, (metric, unit) in METRICS.items():
            if packet[field] is not None:
                rows.append({**common, "metric": metric, "value": packet[field], "unit": unit})
    long = pd.DataFrame(rows, columns=LONG_COLUMNS)
    long["time"] = pd.to_datetime(long["time"], utc=True)
    long["value"] = long["value"].astype(float)
    return long.sort_values("time", kind="stable").reset_index(drop=True)


def last_hours(long: pd.DataFrame, hours: float | None) -> pd.DataFrame:
    """Keep the last `hours` before the NEWEST packet (not before the wall clock).

    The virtual sensors run on simulated time, so the wall clock is no reference.
    """
    if hours is None or long.empty:
        return long
    newest = long["time"].max()
    return long[long["time"] >= newest - pd.Timedelta(hours=hours)]


def series(long: pd.DataFrame, sensor_id: str, metric: str) -> pd.DataFrame:
    """One series of one sensor; one room per sensor_id in this stream."""
    return long[(long["sensor_id"] == sensor_id) & (long["metric"] == metric)]


def latest(long: pd.DataFrame, sensor_id: str, metric: str) -> dict | None:
    """The newest measured value of one series and how far it lags the stream."""
    rows = series(long, sensor_id, metric).dropna(subset=["value"])
    if rows.empty:
        return None
    last = rows.iloc[-1]
    behind = (long["time"].max() - last["time"]).total_seconds()
    # Up to date while no more than one of its own sampling periods is missing.
    late = behind > 2 * INTERVALS.get(sensor_id, 60)
    return {"value": float(last["value"]), "unit": last["unit"],
            "time": last["time"].to_pydatetime(), "behind_seconds": behind, "late": late}


def dropouts(long: pd.DataFrame, sensor_id: str) -> dict:
    """How many packets of one sensor were lost, and when."""
    packets = long[long["sensor_id"] == sensor_id].drop_duplicates("time")
    lost = packets[packets["status"] == "DROPOUT"]
    total = len(packets)
    return {"lost": len(lost), "total": total,
            "percent": 100.0 * len(lost) / total if total else None,
            "times": list(lost["time"])}


# ---------- Derived states (display only) ----------

def co2_band(ppm: float | None) -> str | None:
    """'good' below 800 ppm, 'moderate' from 800 to 1200, 'poor' above 1200."""
    if ppm is None:
        return None
    if ppm < CO2_GOOD_BELOW:
        return "good"
    return "moderate" if ppm <= CO2_POOR_ABOVE else "poor"


def in_comfort(temperature: float | None, humidity: float | None) -> bool | None:
    """True/False inside the comfort zone; None when a value is unknown."""
    if temperature is None or humidity is None:
        return None
    low_t, high_t = COMFORT_TEMPERATURE
    low_h, high_h = COMFORT_HUMIDITY
    return low_t <= temperature <= high_t and low_h <= humidity <= high_h


def stream_freshness(path: Path, now: datetime, demo: bool) -> tuple[str, str]:
    """Describe whether the stream file is still growing (its modification time).

    Packet timestamps are simulated (faster than real time), so the file's
    modification time is the honest signal that the generator is alive.
    """
    if demo:
        return "info", "Recorded data"
    age = now.timestamp() - Path(path).stat().st_mtime
    if age <= LIVE_AFTER_SECONDS:
        return "success", f"Updated {max(age, 0):.0f} s ago"
    return "warning", f"No new data for {age:.0f} s"


# ---------- Comfort chart, time in band, advisor and outdoor summaries ----------

def sensor_table(long: pd.DataFrame, sensor_id: str) -> pd.DataFrame:
    """One row per time for ONE sensor, one column per metric.

    pivot() raises on a repeated reading instead of silently averaging it.
    """
    rows = long[long["sensor_id"] == sensor_id].dropna(subset=["value"])
    if rows.empty:
        return pd.DataFrame()
    table = rows.pivot(index="time", columns="metric", values="value")
    table.columns.name = None
    return table


def time_in_states(long: pd.DataFrame) -> dict:
    """How many indoor readings fall in each state.

    SHT45 and SCD41 sample every 60 s, so a share of readings is a share of time.
    """
    indoor = sensor_table(long, "indoor_sht45")
    comfort = {"inside": 0, "outside": 0}
    if {"temperature", "humidity"} <= set(indoor.columns):
        pairs = indoor[["temperature", "humidity"]].dropna()
        inside = sum(bool(in_comfort(t, h)) for t, h in pairs.itertuples(index=False))
        comfort = {"inside": inside, "outside": len(pairs) - inside}
    bands = {"good": 0, "moderate": 0, "poor": 0}
    for value in series(long, "indoor_scd41", "co2")["value"].dropna():
        bands[co2_band(float(value))] += 1
    return {"comfort": comfort, "co2": bands}


def co2_rate(long: pd.DataFrame, minutes: float = RATE_MINUTES) -> float | None:
    """CO2 change in ppm per HOUR: least-squares slope over the last `minutes`.

    Uses the team's linear_trend (trend_analysis.py), so time spacing is respected.
    """
    data = series(long, "indoor_scd41", "co2").dropna(subset=["value"])
    if data.empty:
        return None
    recent = data[data["time"] >= data["time"].max() - pd.Timedelta(minutes=minutes)]
    points = [{"time": t.isoformat(), "value": float(v)}
              for t, v in zip(recent["time"], recent["value"])]
    slope = linear_trend(points)["slope_per_minute"]
    return None if slope is None else slope * 60.0


def minutes_until(current: float | None, rate_per_hour: float | None,
                  limit: float = CO2_POOR_ABOVE) -> float | None:
    """Minutes until CO2 reaches `limit` at the current rate.

    None when it is not rising or is already at or above the limit: no forecast
    is invented for those cases.
    """
    if current is None or rate_per_hour is None or rate_per_hour <= 0 or current >= limit:
        return None
    return (limit - current) / rate_per_hour * 60.0


def extremes(long: pd.DataFrame, sensor_id: str, metric: str) -> dict | None:
    """Lowest and highest measured value of one series in the window, and when."""
    data = series(long, sensor_id, metric).dropna(subset=["value"])
    if data.empty:
        return None
    low, high = data.loc[data["value"].idxmin()], data.loc[data["value"].idxmax()]
    return {"min": float(low["value"]), "min_time": low["time"].to_pydatetime(),
            "max": float(high["value"]), "max_time": high["time"].to_pydatetime()}


def pressure_tendency(long: pd.DataFrame, hours: float = PRESSURE_HOURS) -> dict | None:
    """BME280 pressure change over the last `hours`: the usual 3-hour barometric tendency.

    None when the window does not reach that far back: no change is invented.
    """
    data = series(long, "outdoor_bme280", "pressure").dropna(subset=["value"]) \
        .set_index("time")["value"]
    if data.empty:
        return None
    start = data.index[-1] - pd.Timedelta(hours=hours)
    if data.index[0] > start:
        return None
    change = float(data.iloc[-1] - data.asof(start))
    trend = "steady" if abs(change) < STEADY_HPA else ("rising" if change > 0 else "falling")
    return {"change": change, "hours": hours, "trend": trend}


# ---------- Sources ----------

def stream_sources() -> list[Path]:
    """The configured live stream first (if any), then the offline demo."""
    configured = os.environ.get("DASH_STREAM_PATH")
    live = Path(configured) if configured else LIVE_STREAM
    if not live.is_absolute():
        live = ROOT / live
    return [path for path in (live, DEMO_STREAM) if path.exists()]


def trend(long: pd.DataFrame, key: str, samples: int) -> dict:
    """Moving average and linear trend of one series, with the team's functions.

    Only measured values go in (lost readings are skipped, never filled). The trend
    describes the window; it is not a forecast. With under 2 readings it is None.
    """
    if key not in TREND_SERIES:
        raise ValueError(f"Unknown series: {key!r}")
    sensor_id, metric = key.split("|")
    data = series(long, sensor_id, metric).dropna(subset=["value"])
    times = [t.to_pydatetime() for t in data["time"]]
    values = [float(v) for v in data["value"]]
    unit = dict(METRICS.values())[metric]
    result = {"key": key, "label": TREND_SERIES[key], "unit": unit, "samples": samples,
              "times": times, "values": values, "summary": basic_summary(values),
              "average": moving_average(values, samples) if values else [],
              "fitted": [], "slope_per_hour": None}
    line = linear_trend([{"time": t.isoformat(), "value": v} for t, v in zip(times, values)])
    if line["slope_per_minute"] is not None:
        result["fitted"] = line["fitted_values"]
        result["slope_per_hour"] = line["slope_per_minute"] * 60.0
    return result
