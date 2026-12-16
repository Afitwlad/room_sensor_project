""" Greetings from Rayhan Labib. The physics part is developed to create more realistic view to the REAL WORLD (the actual air, heat, moisture, and CO2 in the room). 
The environment exists independently of the sensors measuring it, and lets us swap or add new sensors later without rewriting the room's thermodynamic rules.

HOW THEY CONNECT:
virtual_nodes.py imports `SmartRoomPhysics` from this file and calls `physics.step(dt_seconds)`
on every tick to advance time and get the true room state before adding sensor noise and formatting.

WHY THIS PHYSICS ENGINE IS IMPORTANT FOR OUR ROOM SENSOR PROJECT:
Instead of generating fake, disconnected random numbers, this module enforces real cause-and-effect,
*When the room is occupied, breathing steadily raises CO2's concentration ppm and indoor moisture.
*When the radiator heats the room, warmer air holds more vapor, so relative humidity drops naturally.
*When a window opens, indoor temperature and CO2 drop together toward outdoor levels.

FUNCTIONS USED IN THIS FILE:
*saturation_vapor_pressure(temp_c): Computes max water vapor air can hold at `temp_c` (Magnus-Tetens formula).
*calculate_dew_point(temp_c, rh): Derives the dew point temperature (°C).
*RoomState: Clean data container storing one snapshot of all indoor/outdoor physical variables.
**CLASS SmartRoomPhysics.step(dt_seconds): Advances the clock by `dt_seconds` and updates outdoor weather fronts,
  thermostat radiator control (20°C–22°C), heat loss, moisture exchange, and CO2 mass balance.
""" 
from dataclasses import dataclass
from datetime import datetime, timedelta
import math
import random


def saturation_vapor_pressure(temp_c: float) -> float:
    """Magnus-Tetens equation: saturation vapor pressure (hPa) at temp_c."""
    return 6.112 * math.exp((17.62 * temp_c) / (243.12 + temp_c))


def calculate_dew_point(temp_c: float, rh: float) -> float:
    """Calculates physical dew point (°C) from temperature and relative humidity."""
    rh_safe = max(1.0, min(100.0, rh))
    gamma = math.log(rh_safe / 100.0) + (17.62 * temp_c) / (243.12 + temp_c)
    return (243.12 * gamma) / (17.62 - gamma)


@dataclass
class RoomState:
    timestamp: datetime
    indoor_temp_c: float
    indoor_rh: float
    dew_point_c: float
    co2_ppm: float
    outdoor_temp_c: float
    outdoor_rh: float
    pressure_hpa: float
    occupants: int
    window_open: bool
    radiator_on: bool


class SmartRoomPhysics:
    """
    Continuous thermodynamic & air-quality model of a 45 m³ room.
    Couples heat transfer, vapor pressure, CO2 respiration, and weather fronts.
    """

    def __init__(self, start_time: datetime, room_volume_m3: float = 45.0, seed: int = 42):
        self.rng = random.Random(seed)
        self.start_time = start_time
        self.now = start_time
        self.volume = room_volume_m3

        # Initial realistic state
        self.outdoor_temp = 7.5
        self.outdoor_vapor_hpa = 8.2
        self.pressure_hpa = 1016.0

        self.indoor_temp = 20.6
        self.indoor_vapor_hpa = 11.4  # ~47% RH at 20.6°C
        self.co2_ppm = 450.0

        # Interactive overrides (UI teammate can toggle these live!)
        self.manual_window_open: bool | None = None
        self.manual_occupants: int | None = None
        self.radiator_on: bool = False

    def step(self, dt_seconds: float) -> RoomState:
        self.now += timedelta(seconds=dt_seconds)
        elapsed_h = (self.now - self.start_time).total_seconds() / 3600.0
        hour = self.now.hour + self.now.minute / 60.0

        # 1. Outdoor diurnal temperature & barometric weather front
        diurnal = -3.8 * math.cos(2 * math.pi * (hour - 5.0) / 24.0)
        weather_wave = -2.2 * math.sin(2 * math.pi * elapsed_h / 36.0)
        target_out_t = 8.0 + diurnal + weather_wave
        self.outdoor_temp += (target_out_t - self.outdoor_temp) * (dt_seconds / 1800.0)

        target_pressure = 1015.0 + 8.0 * math.cos(2 * math.pi * elapsed_h / 36.0)
        self.pressure_hpa += (target_pressure - self.pressure_hpa) * (dt_seconds / 3600.0)

        target_out_vapor = 0.78 * saturation_vapor_pressure(self.outdoor_temp)
        self.outdoor_vapor_hpa += (target_out_vapor - self.outdoor_vapor_hpa) * (dt_seconds / 2400.0)

        # 2. Schedule or UI-controlled occupancy & window ventilation
        auto_window = (8.25 <= hour <= 8.50) or (18.0 <= hour <= 18.20)
        auto_people = 2 if (17.5 <= hour <= 23.5 or 0.0 <= hour <= 8.0) else 1

        window_open = self.manual_window_open if self.manual_window_open is not None else auto_window
        occupants = self.manual_occupants if self.manual_occupants is not None else auto_people

        # 3. Thermostat hysteresis (heats below 20.0°C, turns off above 22.0°C)
        if self.indoor_temp < 20.0:
            self.radiator_on = True
        elif self.indoor_temp > 22.0:
            self.radiator_on = False

        # 4. Thermal balance 
        room_heat_capacity = self.volume * 1200.0 * 4.5
        thermal_tau = 420.0 if window_open else 5400.0
        heat_loss = (self.outdoor_temp - self.indoor_temp) / thermal_tau
        radiator_gain = (1200.0 / room_heat_capacity) if (self.radiator_on and not window_open) else 0.0
        body_heat = (occupants * 100.0) / room_heat_capacity  # ~100W metabolic heat per person
        self.indoor_temp += (heat_loss + radiator_gain + body_heat) * dt_seconds

        # 5. Moisture & CO2 mass balance (scaled by room volume)
        air_tau = 350.0 if window_open else 10800.0
        vapor_flow = (self.outdoor_vapor_hpa - self.indoor_vapor_hpa) / air_tau
        human_moisture = (occupants * 0.20) / 3600.0
        self.indoor_vapor_hpa += (vapor_flow + human_moisture) * dt_seconds

        # Human exhales ~18 L/h of CO2 -> ~400 ppm/h in a 45 m³ room
        co2_ventilation = (420.0 - self.co2_ppm) / air_tau
        co2_respiration = (occupants * 18000.0 / self.volume) / 3600.0
        self.co2_ppm += (co2_ventilation + co2_respiration) * dt_seconds

        indoor_rh = max(15.0, min(98.0, 100.0 * self.indoor_vapor_hpa / saturation_vapor_pressure(self.indoor_temp)))
        outdoor_rh = max(20.0, min(100.0, 100.0 * self.outdoor_vapor_hpa / saturation_vapor_pressure(self.outdoor_temp)))

        return RoomState(
            timestamp=self.now,
            indoor_temp_c=self.indoor_temp,
            indoor_rh=indoor_rh,
            dew_point_c=calculate_dew_point(self.indoor_temp, indoor_rh),
            co2_ppm=self.co2_ppm,
            outdoor_temp_c=self.outdoor_temp,
            outdoor_rh=outdoor_rh,
            pressure_hpa=self.pressure_hpa,
            occupants=occupants,
            window_open=window_open,
            radiator_on=self.radiator_on,
        )