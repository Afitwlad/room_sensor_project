"""Greetings from Rayhan Labib. This is the main data generating part for our project.
This is the bridge between `SmartRoomPhysics` (physics.py) and our team's Data Analysis & UI modules.
It calls `physics.step(dt_seconds)` to read the true room environment, then applies realistic hardware behavior for sensors.

4 most suitable sensors are used in this project:
* Sensirion SHT45 (Indoor, dt=60s): High-precision temperature & humidity (±0.1°C). INDOOR ONLY.
* Sensirion SCD41 (Indoor, dt=60s): CO2 concentration in ppm.
* Bosch BME280 (Outdoor, dt=300s): Temperature, humidity, and barometric pressure (hPa). FOR OUTDOOR.
* DS18B20 Probe (Outdoor, dt=300s): Waterproof probe with thermal lag, 0.0625°C steps, and 1.5% dropouts.
"""
from datetime import datetime, timezone
import json
from pathlib import Path
import random
import time
from typing import Generator

try:
    from sensors.physics import SmartRoomPhysics, calculate_dew_point
except ModuleNotFoundError:
    from physics import SmartRoomPhysics, calculate_dew_point


def _emit_sensor_packet(
    sensor_type: str,
    state,
    rng: random.Random,
    probe_lag_temp: float,
) -> tuple[dict, float]:
    """Formats one hardware-accurate telemetry packet from a RoomState snapshot."""
    ts = state.timestamp.isoformat()

    if sensor_type == "SHT45":
        t = round(state.indoor_temp_c + rng.gauss(0.0, 0.05), 2)
        rh = round(max(0.0, min(100.0, state.indoor_rh + rng.gauss(0.0, 0.5))), 2)
        return {
            "timestamp": ts,
            "sensor_id": "indoor_sht45",
            "model": "Sensirion SHT45",
            "zone": "indoor",
            "temperature_c": t,
            "humidity_rh": rh,
            "dew_point_c": round(calculate_dew_point(t, rh), 2),
            "co2_ppm": None,
            "pressure_hpa": None,
            "status": "OK",
        }, probe_lag_temp

    if sensor_type == "SCD41":
        # NDIR CO2 sensor (ppm) + secondary temp/RH
        co2 = round(state.co2_ppm + rng.gauss(0.0, 12.0), 1)
        t = round(state.indoor_temp_c + rng.gauss(0.0, 0.15), 2)
        rh = round(max(0.0, min(100.0, state.indoor_rh + rng.gauss(0.0, 1.2))), 2)
        return {
            "timestamp": ts,
            "sensor_id": "indoor_scd41",
            "model": "Sensirion SCD41",
            "zone": "indoor",
            "temperature_c": t,
            "humidity_rh": rh,
            "dew_point_c": round(calculate_dew_point(t, rh), 2),
            "co2_ppm": co2,
            "pressure_hpa": None,
            "status": "OK",
        }, probe_lag_temp

    if sensor_type == "BME280":
        t = round(state.outdoor_temp_c + 0.25 + rng.gauss(0.0, 0.2), 2)
        rh = round(max(0.0, min(100.0, state.outdoor_rh + rng.gauss(0.0, 1.5))), 2)
        p = round(state.pressure_hpa + rng.gauss(0.0, 0.1), 2)
        return {
            "timestamp": ts,
            "sensor_id": "outdoor_bme280",
            "model": "Bosch BME280",
            "zone": "outdoor",
            "temperature_c": t,
            "humidity_rh": rh,
            "dew_point_c": round(calculate_dew_point(t, rh), 2),
            "co2_ppm": None,
            "pressure_hpa": p,
            "status": "OK",
        }, probe_lag_temp

    if sensor_type == "DS18B20":
        # Thermal lag through stainless steel casing + 12-bit (0.0625°C) quantization
        probe_lag_temp += (state.outdoor_temp_c - probe_lag_temp) * 0.45
        stepped_t = round(round((probe_lag_temp + rng.gauss(0.0, 0.15)) / 0.0625) * 0.0625, 4)
        fault = rng.random() < 0.015  # 1.5% dropout for Data Analysis fault detector
        return {
            "timestamp": ts,
            "sensor_id": "outdoor_ds18b20",
            "model": "DS18B20 Probe",
            "zone": "outdoor",
            "temperature_c": None if fault else stepped_t,
            "humidity_rh": None,
            "dew_point_c": None,
            "co2_ppm": None,
            "pressure_hpa": None,
            "status": "DROPOUT" if fault else "OK",
        }, probe_lag_temp

    raise ValueError(f"Unknown sensor_type: {sensor_type}")


def virtual_sensor_generator(
    sensor_type: str,
    physics: SmartRoomPhysics,
    dt_seconds: int,
    real_time: bool = True,
    speed: float = 60.0,
    seed: int = 42,
) -> Generator[dict, None, None]:
    """Emits hardware-accurate telemetry packets for a single virtual sensor."""
    rng = random.Random(seed + sum(ord(c) for c in sensor_type))
    probe_lag_temp = physics.outdoor_temp

    while True:
        state = physics.step(dt_seconds)
        packet, probe_lag_temp = _emit_sensor_packet(sensor_type, state, rng, probe_lag_temp)
        yield packet

        if real_time:
            time.sleep(dt_seconds / max(0.1, speed))


def stream_all_sensors(
    real_time: bool = True, speed: float = 60.0
) -> tuple[SmartRoomPhysics, Generator[dict, None, None]]:
    """
    Returns (physics_controller, live_generator).
    All 4 virtual sensors share one SmartRoomPhysics instance so live
    manual_window_open and manual_occupants overrides affect every sensor.
    """
    start = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    physics = SmartRoomPhysics(start)

    sensor_schedule = (
        ("SHT45", 60),
        ("SCD41", 60),
        ("BME280", 300),
        ("DS18B20", 300),
    )

    def _merged_stream() -> Generator[dict, None, None]:
        rngs = {
            name: random.Random(42 + sum(ord(c) for c in name))
            for name, _ in sensor_schedule
        }
        probe_lag_temp = physics.outdoor_temp
        tick_seconds = 60
        elapsed_seconds = 0

        while True:
            state = physics.step(tick_seconds)
            elapsed_seconds += tick_seconds

            for name, interval in sensor_schedule:
                if elapsed_seconds % interval == 0:
                    packet, probe_lag_temp = _emit_sensor_packet(
                        name, state, rngs[name], probe_lag_temp
                    )
                    yield packet

            if real_time:
                time.sleep(tick_seconds / max(0.1, speed))

    return physics, _merged_stream()


if __name__ == "__main__":
    out_file = Path("data/live_stream.jsonl")
    out_file.parent.mkdir(exist_ok=True)
    _, stream = stream_all_sensors(real_time=True, speed=60.0)

    print("Streaming live virtual sensor telemetry (Ctrl+C to stop)...")
    with out_file.open("a", encoding="utf-8") as f:
        for packet in stream:
            line = json.dumps(packet)
            print(line)
            f.write(line + "\n")
            f.flush()