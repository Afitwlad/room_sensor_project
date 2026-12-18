"""Checks for sensor_calibration.py and calibration_report.py.

Run: python -m unittest discover -s checks -p "test_sensor_calibration.py" -v
"""
import contextlib
import io
import json
from math import nan
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import calibration_report as report
import sensor_calibration as cal
from sensors.physics import SmartRoomPhysics, calculate_dew_point
from sensors.virtual_nodes import virtual_sensor_generator


PAIR = cal.CalibrationPair("outdoor_bme280", "outdoor_ds18b20", "temperature_c")


def packet(sensor_id, minute, temperature=None, humidity=None, status="OK"):
    return {"timestamp": f"2026-12-16T14:{minute:02d}:00+00:00", "sensor_id": sensor_id,
            "model": sensor_id.split("_")[-1].upper(),
            "zone": "outdoor" if sensor_id.startswith("outdoor") else "indoor",
            "temperature_c": temperature, "humidity_rh": humidity,
            "dew_point_c": None, "co2_ppm": None, "pressure_hpa": None, "status": status}


def outdoor_pair(bias=0.25, scale=1.0, count=30):
    """BME280 reads scale * truth + bias; DS18B20 reads the truth."""
    packets = []
    for minute in range(count):
        truth = 5.0 + minute * 0.2
        packets.append(packet("outdoor_ds18b20", minute, truth))
        packets.append(packet("outdoor_bme280", minute, scale * truth + bias))
    return packets


class ValueChecks(unittest.TestCase):
    def test_dropouts_and_bad_values_are_skipped(self):
        self.assertEqual(cal.value_of(packet("x", 0, 7.5), "temperature_c"), 7.5)
        self.assertIsNone(cal.value_of(packet("x", 0, 7.5, status="DROPOUT"), "temperature_c"))
        self.assertIsNone(cal.value_of(packet("x", 0, None), "temperature_c"))
        self.assertIsNone(cal.value_of(packet("x", 0, nan), "temperature_c"))
        self.assertIsNone(cal.value_of(packet("x", 0, True), "temperature_c"))

    def test_pairs_need_both_sensors_at_the_same_time(self):
        packets = [packet("outdoor_bme280", 0, 8.0), packet("outdoor_ds18b20", 0, 7.7),
                   packet("outdoor_bme280", 5, 8.5), packet("outdoor_ds18b20", 5, None,
                                                            status="DROPOUT"),
                   packet("outdoor_ds18b20", 10, 9.0)]
        self.assertEqual(cal.paired_values(packets, PAIR), [(8.0, 7.7)])

    def test_a_wild_pair_is_dropped(self):
        pairs = [(10.0 + i * 0.1, 9.75 + i * 0.1 + (0.01 if i % 2 else -0.01))
                 for i in range(20)]
        pairs.append((10.0, 30.0))
        kept = cal.drop_outliers(pairs)
        self.assertEqual(len(kept), 20)
        self.assertNotIn((10.0, 30.0), kept)


class FitChecks(unittest.TestCase):
    def test_offset_method_recovers_the_bias(self):
        fitted = cal.fit_pair(cal.paired_values(outdoor_pair(bias=0.25), PAIR), "offset")
        self.assertEqual(fitted["scale"], 1.0)
        self.assertAlmostEqual(fitted["offset"], -0.25, places=6)
        self.assertEqual(fitted["pairs"], 30)

    def test_line_method_recovers_scale_and_offset(self):
        fitted = cal.fit_pair(cal.paired_values(outdoor_pair(bias=0.5, scale=1.1), PAIR), "line")
        self.assertAlmostEqual(fitted["scale"], 1 / 1.1, places=5)
        self.assertAlmostEqual(fitted["offset"], -0.5 / 1.1, places=5)

    def test_offset_is_the_default(self):
        self.assertEqual(cal.fit_calibration(outdoor_pair())["method"], "offset")

    def test_too_few_readings_or_unknown_method_raise(self):
        with self.assertRaises(ValueError):
            cal.fit_pair([(1.0, 1.0)] * 3)
        with self.assertRaises(ValueError):
            cal.fit_pair([(1.0, 1.0)] * 20, "cubic")

    def test_pairs_without_data_are_skipped_not_invented(self):
        result = cal.fit_calibration(outdoor_pair())
        self.assertEqual(list(result["coefficients"]), ["outdoor_bme280"])
        skipped = {(s["sensor_id"], s["field"]) for s in result["skipped"]}
        self.assertEqual(skipped, {("indoor_scd41", "temperature_c"),
                                   ("indoor_scd41", "humidity_rh")})


class ApplyChecks(unittest.TestCase):
    COEFFICIENTS = {"indoor_scd41": {
        "temperature_c": {"scale": 1.0, "offset": -0.5},
        "humidity_rh": {"scale": 1.0, "offset": 10.0}}}

    def test_only_the_copy_changes_and_the_dew_point_follows(self):
        raw = packet("indoor_scd41", 0, 21.0, 50.0)
        corrected = cal.calibrate_packet(raw, self.COEFFICIENTS)
        self.assertEqual(raw["temperature_c"], 21.0)
        self.assertNotIn("calibrated", raw)
        self.assertEqual(corrected["temperature_c"], 20.5)
        self.assertEqual(corrected["humidity_rh"], 60.0)
        self.assertEqual(corrected["dew_point_c"], round(calculate_dew_point(20.5, 60.0), 2))
        self.assertTrue(corrected["calibrated"])

    def test_packets_parsed_by_the_dashboard_can_be_paired(self):
        from visualization.data import parse_packet
        parsed = [parse_packet(p) for p in outdoor_pair()]
        self.assertEqual(len(cal.paired_values(parsed, PAIR)), 30)

    def test_humidity_stays_within_0_and_100(self):
        corrected = cal.calibrate_packet(packet("indoor_scd41", 0, 21.0, 95.0), self.COEFFICIENTS)
        self.assertEqual(corrected["humidity_rh"], 100.0)

    def test_other_sensors_and_dropouts_are_left_alone(self):
        other = packet("indoor_sht45", 0, 21.0, 50.0)
        self.assertEqual(cal.calibrate_packet(other, self.COEFFICIENTS), other)
        dropout = packet("indoor_scd41", 0, None, None, status="DROPOUT")
        self.assertEqual(cal.calibrate_packet(dropout, self.COEFFICIENTS), dropout)


class FileChecks(unittest.TestCase):
    def test_saved_coefficients_load_back(self):
        result = cal.fit_calibration(outdoor_pair())
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "calibration.json"
            cal.save_calibration(result, path, "test")
            loaded = cal.load_coefficients(path)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["source"], "test")
        self.assertEqual(loaded, result["coefficients"])

    def test_only_the_latest_run_is_used(self):
        older = [{**p, "temperature_c": p["temperature_c"] + (5.0 if "bme" in p["sensor_id"]
                                                              else 0.0)}
                 for p in outdoor_pair(count=30)]
        newer = outdoor_pair(count=12)
        packets = cal.latest_run(older + newer)
        self.assertEqual(len(packets), 24)
        offset = cal.fit_calibration(packets)["coefficients"]["outdoor_bme280"]
        self.assertAlmostEqual(offset["temperature_c"]["offset"], -0.25, places=6)

    def test_the_command_line_uses_the_latest_run(self):
        older = outdoor_pair(bias=3.0, count=30)
        newer = outdoor_pair(bias=0.25, count=12)
        with tempfile.TemporaryDirectory() as folder:
            data, out = Path(folder) / "stream.jsonl", Path(folder) / "fit.json"
            data.write_text("\n".join(json.dumps(p) for p in older + newer) + "\n",
                            encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                cal.main(["--file", str(data), "--out", str(out)])
            fitted = cal.load_coefficients(out)["outdoor_bme280"]["temperature_c"]
        self.assertAlmostEqual(fitted["offset"], -0.25, places=6)

    def test_broken_coefficients_are_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "calibration.json"
            path.write_text(json.dumps({"coefficients": {"s": {"temperature_c": {
                "scale": "one", "offset": 0}}}}), encoding="utf-8")
            with self.assertRaises(ValueError):
                cal.load_coefficients(path)

    def test_dew_point_matches_the_simulation(self):
        for t, rh in ((20.5, 60.0), (-3.0, 85.0), (30.0, 0.5), (8.0, 100.0)):
            self.assertAlmostEqual(cal.dew_point(t, rh), calculate_dew_point(t, rh), places=9)


class TruthChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.packets, cls.truth = report.simulate(8)

    def test_recording_the_truth_does_not_change_the_readings(self):
        start = report.START
        plain = virtual_sensor_generator("BME280", SmartRoomPhysics(start), 300, real_time=False)
        wrapped = virtual_sensor_generator("BME280", report.RecordingPhysics(
            SmartRoomPhysics(start)), 300, real_time=False)
        self.assertEqual([next(plain) for _ in range(20)], [next(wrapped) for _ in range(20)])

    def test_calibration_brings_the_bme280_closer_to_the_truth(self):
        coefficients = cal.fit_calibration(self.packets)["coefficients"]
        self.assertAlmostEqual(coefficients["outdoor_bme280"]["temperature_c"]["offset"],
                               -0.25, delta=0.1)
        rows = {(r["sensor_id"], r["field"]): r
                for r in report.compare(self.packets, self.truth, coefficients)}
        bme = rows["outdoor_bme280", "temperature_c"]
        self.assertLess(bme["calibrated"]["rmse"], bme["raw"]["rmse"])
        self.assertLess(abs(bme["calibrated"]["bias"]), abs(bme["raw"]["bias"]))

    def test_report_names_every_calibrated_series(self):
        fits = {m: cal.fit_calibration(self.packets, m) for m in cal.METHODS}
        results = {m: report.compare(self.packets, self.truth, fits[m]["coefficients"])
                   for m in cal.METHODS}
        text = report.build_report(8, fits, results, report.reference_rows(self.packets,
                                                                           self.truth))
        for name in ("indoor_scd41", "outdoor_bme280", "outdoor_ds18b20", "RMSE"):
            self.assertIn(name, text)


class DashboardChecks(unittest.TestCase):
    """A copy of the demo recording under another name stands in for a live stream."""

    @classmethod
    def setUpClass(cls):
        import dash_app
        cls.app = dash_app
        cls.demo = str(ROOT / "data" / "virtual_demo.jsonl")
        cls.folder = tempfile.TemporaryDirectory()
        cls.live = str(Path(cls.folder.name) / "live_stream.jsonl")
        Path(cls.live).write_bytes(Path(cls.demo).read_bytes())

    @classmethod
    def tearDownClass(cls):
        cls.folder.cleanup()

    def output(self, tab, component, source=None):
        outputs = self.app.update_room(0, source or self.live, "6", tab,
                                       "indoor_scd41|co2", 15)
        index = [cid for _, cid, _ in self.app.TARGETS].index(component)
        return str(outputs[4 + index])

    def test_the_outdoor_tile_shows_the_calibrated_reading(self):
        raw = cal.load_packets(Path(self.live))
        newest = [p for p in raw if p["sensor_id"] == "outdoor_bme280"][-1]["temperature_c"]
        corrected = cal.calibrate_packet(
            {"sensor_id": "outdoor_bme280", "temperature_c": newest, "status": "OK"},
            cal.fit_calibration(raw)["coefficients"])["temperature_c"]
        tiles = self.output("outdoor", "out-tiles")
        self.assertIn(f"{corrected:.1f} °C", tiles)
        self.assertNotEqual(f"{newest:.1f}", f"{corrected:.1f}")

    def test_the_sensors_tab_lists_the_corrections_with_raw_and_calibrated(self):
        table = self.output("sensors", "calibration-table")
        for text in ("BME280", "DS18B20", "-0.26 °C", "applied", "Latest raw",
                     "Latest calibrated"):
            self.assertIn(text, table)

    def test_the_demo_is_shown_as_recorded(self):
        raw = cal.load_packets(Path(self.demo))
        newest = [p for p in raw if p["sensor_id"] == "outdoor_bme280"][-1]["temperature_c"]
        self.assertIn(f"{newest:.1f} °C", self.output("outdoor", "out-tiles", self.demo))
        table = self.output("sensors", "calibration-table", self.demo)
        self.assertIn("Live data only", table)
        self.assertNotIn("applied", table)

    def test_there_is_no_raw_switch(self):
        layout = str(self.app.app.layout())
        self.assertNotIn("'Raw'", layout)
        self.assertNotIn("id='calibration'", layout)


if __name__ == "__main__":
    unittest.main()
