"""Checks for the optional Plotly + Dash dashboard (dash_app.py, visualization/).

They need dash, plotly and pandas (requirements-dashboard.txt); otherwise the
whole module is skipped. No server is started and no supplied file is modified.
Fixture: data/virtual_demo.jsonl, 8 h recorded from sensors/virtual_nodes.py.
"""
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

try:
    import dash
    import pandas as pd
    import plotly
except ImportError:
    raise unittest.SkipTest("The Dash checks need: pip install -r requirements-dashboard.txt")

from dash import no_update

from sensors.physics import calculate_dew_point
from visualization import figures
from visualization.data import (DEMO_STREAM, co2_band, co2_rate, dropouts, in_comfort,
                                keep_latest_run, last_hours, latest, minutes_until,
                                parse_packet, read_stream_tail, sensor_table,
                                stream_freshness, time_in_states, to_long, extremes,
                                pressure_tendency, trend, TREND_SERIES)
from visualization import layout
from visualization.layout import room_banner, ventilation_tile

ROOT = Path(__file__).resolve().parents[1]
T0 = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)


def packet(minutes=0, sensor="indoor_sht45", **values):
    """One valid packet in the format of sensors/virtual_nodes.py."""
    base = {"timestamp": (T0 + timedelta(minutes=minutes)).isoformat(), "sensor_id": sensor,
            "model": "test", "zone": sensor.split("_")[0], "temperature_c": None,
            "humidity_rh": None, "dew_point_c": None, "co2_ppm": None,
            "pressure_hpa": None, "status": "OK"}
    if not values:
        values = {"temperature_c": 21.0}
    return {**base, **values}


def write_lines(directory, lines, ending="\n"):
    path = Path(directory) / "stream.jsonl"
    path.write_text("".join(line + ending for line in lines), encoding="utf-8")
    return path


def demo():
    return to_long(keep_latest_run(read_stream_tail(DEMO_STREAM)))


class PacketChecks(unittest.TestCase):
    def test_valid_packet_becomes_aware_utc(self):
        parsed = parse_packet(packet(temperature_c=20.5, humidity_rh=45.0))
        self.assertEqual(parsed["time"], T0)
        self.assertEqual(parsed["temperature_c"], 20.5)
        self.assertIsNone(parsed["co2_ppm"])

    def test_bad_packets_are_rejected(self):
        bad = [
            [], {"timestamp": T0.isoformat()},
            {**packet(), "timestamp": "2026-12-16T12:00:00"},
            {**packet(), "zone": "attic"},
            {**packet(), "status": "BROKEN"},
            packet(temperature_c=True), packet(temperature_c=float("nan")),
            packet(temperature_c="21"),
            {**packet(temperature_c=8.0), "status": "DROPOUT"},
            packet(temperature_c=None),
        ]
        for raw in bad:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_packet(raw)


class StreamChecks(unittest.TestCase):
    def test_reads_without_changing_the_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = write_lines(directory, [json.dumps(packet(i)) for i in range(3)])
            before = path.read_bytes()
            self.assertEqual(len(read_stream_tail(path)), 3)
            self.assertEqual(path.read_bytes(), before)

    def test_incomplete_last_line_is_skipped(self):
        with tempfile.TemporaryDirectory() as directory:
            path = write_lines(directory, [json.dumps(packet(0))])
            with path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(packet(1))[:30])
            self.assertEqual(len(read_stream_tail(path)), 1)

    def test_windows_line_endings_are_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = write_lines(directory, [json.dumps(packet(i)) for i in range(2)], "\r\n")
            self.assertEqual(len(read_stream_tail(path)), 2)

    def test_tail_is_bounded_and_drops_the_cut_first_line(self):
        with tempfile.TemporaryDirectory() as directory:
            lines = [json.dumps(packet(i)) for i in range(50)]
            path = write_lines(directory, lines)
            tail = read_stream_tail(path, max_bytes=len(lines[0]) * 5)
            self.assertLessEqual(len(tail), 5)
            self.assertEqual(tail[-1]["time"], T0 + timedelta(minutes=49))

    def test_invalid_line_is_an_error_not_skipped(self):
        with tempfile.TemporaryDirectory() as directory:
            path = write_lines(directory, [json.dumps(packet(0)), "{broken", json.dumps(packet(2))])
            with self.assertRaisesRegex(ValueError, "line 2"):
                read_stream_tail(path)

    def test_missing_file_raises(self):
        with self.assertRaises(OSError):
            read_stream_tail(ROOT / "data" / "does_not_exist.jsonl")

    def test_restarted_generator_keeps_only_the_latest_run(self):
        packets = [parse_packet(packet(m)) for m in (0, 1, 2, 300, 301, 0, 1)]
        self.assertEqual([p["time"] for p in keep_latest_run(packets)],
                         [T0, T0 + timedelta(minutes=1)])

    def test_restart_after_the_old_run_ended_is_found_by_the_gap(self):
        packets = [parse_packet(packet(m)) for m in (0, 1, 2, 30, 31)]
        self.assertEqual([p["time"] for p in keep_latest_run(packets)],
                         [T0 + timedelta(minutes=30), T0 + timedelta(minutes=31)])

    def test_lost_readings_and_slow_sensors_do_not_split_a_run(self):
        probe = {0: packet(0, "outdoor_ds18b20", temperature_c=7.5),
                 5: packet(5, "outdoor_ds18b20", temperature_c=None, status="DROPOUT"),
                 10: packet(10, "outdoor_ds18b20", temperature_c=7.6)}
        raw = []
        for minute in range(11):
            raw.append(packet(minute))
            if minute in probe:
                raw.append(probe[minute])
        packets = [parse_packet(p) for p in raw]
        self.assertEqual(keep_latest_run(packets), packets)


class TableChecks(unittest.TestCase):
    def test_one_row_per_series_and_contract_units(self):
        long = demo()
        self.assertFalse(long.duplicated(["time", "room", "sensor_id", "metric"]).any())
        units = long.groupby("metric")["unit"].unique().map(list).to_dict()
        self.assertEqual(units, {"co2": ["ppm"], "dew_point": ["C"], "humidity": ["%"],
                                 "pressure": ["hPa"], "temperature": ["C"]})
        self.assertEqual(set(long["room"]), {"indoor", "outdoor"})

    def test_dropout_becomes_a_gap_not_a_zero(self):
        raw = [packet(0, "outdoor_ds18b20", temperature_c=7.5),
               {**packet(5, "outdoor_ds18b20", temperature_c=None), "status": "DROPOUT"},
               packet(10, "outdoor_ds18b20", temperature_c=7.25)]
        long = to_long([parse_packet(p) for p in raw])
        self.assertEqual(len(long), 3)
        self.assertTrue(math.isnan(long.iloc[1]["value"]))
        info = dropouts(long, "outdoor_ds18b20")
        self.assertEqual((info["lost"], info["total"]), (1, 3))
        self.assertEqual(info["times"], [pd.Timestamp(T0 + timedelta(minutes=5))])
        self.assertEqual(latest(long, "outdoor_ds18b20", "temperature")["value"], 7.25)

    def test_demo_dropouts(self):
        info = dropouts(demo(), "outdoor_ds18b20")
        self.assertEqual((info["lost"], info["total"]), (2, 96))

    def test_window_counts_back_from_the_newest_packet(self):
        long = demo()
        view = last_hours(long, 1)
        self.assertEqual(view["time"].max(), long["time"].max())
        self.assertEqual(view["time"].min(), long["time"].max() - pd.Timedelta(hours=1))
        self.assertIs(last_hours(long, None), long)

    def test_latest_reports_how_far_it_lags(self):
        raw = [packet(0, "outdoor_bme280", temperature_c=5.0), packet(15, temperature_c=21.0)]
        long = to_long([parse_packet(p) for p in raw])
        outdoor = latest(long, "outdoor_bme280", "temperature")
        self.assertEqual(outdoor["behind_seconds"], 900)
        self.assertTrue(outdoor["late"])
        self.assertFalse(latest(long, "indoor_sht45", "temperature")["late"])
        self.assertIsNone(latest(long, "indoor_scd41", "co2"))

    def test_supplied_dew_point_matches_the_physics_formula(self):
        for p in read_stream_tail(DEMO_STREAM)[:50]:
            if p["dew_point_c"] is not None:
                expected = calculate_dew_point(p["temperature_c"], p["humidity_rh"])
                self.assertAlmostEqual(p["dew_point_c"], expected, places=1)


class StateChecks(unittest.TestCase):
    def test_co2_band_limits(self):
        for ppm, band in [(450, "good"), (799.9, "good"), (800, "moderate"),
                          (1200, "moderate"), (1200.1, "poor"), (None, None)]:
            with self.subTest(ppm=ppm):
                self.assertEqual(co2_band(ppm), band)

    def test_comfort_limits_are_included_and_missing_is_unknown(self):
        for t, rh, expected in [(20.0, 40.0, True), (24.0, 60.0, True), (19.9, 50.0, False),
                                (22.0, 60.1, False), (None, 50.0, None), (22.0, None, None)]:
            with self.subTest(t=t, rh=rh):
                self.assertEqual(in_comfort(t, rh), expected)

    def test_stream_freshness_uses_the_file_time(self):
        with tempfile.TemporaryDirectory() as directory:
            path = write_lines(directory, [json.dumps(packet())])
            now = datetime.now(timezone.utc)
            self.assertEqual(stream_freshness(path, now, demo=False)[0], "success")
            old = now.timestamp() - 120
            os.utime(path, (old, old))
            level, text = stream_freshness(path, now, demo=False)
            self.assertEqual(level, "warning")
            self.assertIn("120 s", text)
            self.assertEqual(stream_freshness(path, now, demo=True)[0], "info")


def indoor(minute, temperature, humidity, co2):
    """SHT45 and SCD41 packets for the same minute."""
    return [parse_packet(packet(minute, temperature_c=temperature, humidity_rh=humidity,
                                dew_point_c=calculate_dew_point(temperature, humidity))),
            parse_packet(packet(minute, "indoor_scd41", temperature_c=temperature,
                                humidity_rh=humidity, co2_ppm=co2))]


class AdvisorChecks(unittest.TestCase):
    def test_sensor_table_pairs_metrics_of_one_reading(self):
        long = to_long(indoor(0, 21.0, 45.0, 600) + indoor(1, 21.5, 44.0, 610))
        table = sensor_table(long, "indoor_sht45")
        self.assertEqual(list(table["temperature"]), [21.0, 21.5])
        self.assertEqual(list(table["humidity"]), [45.0, 44.0])
        self.assertNotIn("co2", table.columns)

    def test_time_in_states_counts_readings(self):
        long = to_long(indoor(0, 21.0, 45.0, 600) + indoor(1, 26.0, 45.0, 900)
                       + indoor(2, 22.0, 50.0, 1500) + indoor(3, 22.0, 50.0, 1200))
        self.assertEqual(time_in_states(long), {"comfort": {"inside": 3, "outside": 1},
                                                "co2": {"good": 1, "moderate": 2, "poor": 1}})
        self.assertEqual(time_in_states(to_long([])),
                         {"comfort": {"inside": 0, "outside": 0},
                          "co2": {"good": 0, "moderate": 0, "poor": 0}})

    def test_co2_rate_uses_elapsed_time(self):
        long = to_long([p for m in (0, 1, 3, 4) for p in indoor(m, 21.0, 45.0, 500 + 10 * m)])
        self.assertAlmostEqual(co2_rate(long), 600.0)
        self.assertIsNone(co2_rate(to_long(indoor(0, 21.0, 45.0, 500))))
        self.assertIsNone(co2_rate(to_long([])))

    def test_minutes_until_the_limit(self):
        self.assertAlmostEqual(minutes_until(1000.0, 600.0), 20.0)
        for current, rate in [(1000.0, 0.0), (1000.0, -50.0), (1200.0, 100.0),
                              (1300.0, 100.0), (None, 100.0), (1000.0, None)]:
            with self.subTest(current=current, rate=rate):
                self.assertIsNone(minutes_until(current, rate))

    def test_advisor_tile_texts(self):
        rising = to_long([p for m in range(10) for p in indoor(m, 21.0, 45.0, 900 + 10 * m)])
        self.assertIn("1200 ppm in about 21 min", str(ventilation_tile(rising)))
        high = to_long([p for m in range(3) for p in indoor(m, 21.0, 45.0, 1300 + m)])
        self.assertIn("open a window", str(ventilation_tile(high)))
        falling = to_long([p for m in range(3) for p in indoor(m, 21.0, 45.0, 900 - 10 * m)])
        self.assertIn("not rising", str(ventilation_tile(falling)))
        self.assertIn("Not enough", str(ventilation_tile(to_long([]))))


TIME_CHARTS = [
    (figures.overview_figure, "°C"),
    (figures.indoor_temperature_figure, "°C"),
    (figures.indoor_humidity_figure, "%"),
    (figures.co2_figure, "ppm"),
    (figures.outdoor_temperature_figure, "°C"),
    (figures.outdoor_humidity_figure, "%"),
    (figures.pressure_figure, "hPa"),
]


class OutdoorChecks(unittest.TestCase):
    def test_extremes_and_their_times(self):
        raw = [packet(m, "outdoor_bme280", temperature_c=t) for m, t in ((0, 5.0), (5, 3.5), (10, 6.0))]
        ext = extremes(to_long([parse_packet(p) for p in raw]), "outdoor_bme280", "temperature")
        self.assertEqual((ext["min"], ext["max"]), (3.5, 6.0))
        self.assertEqual(ext["min_time"], T0 + timedelta(minutes=5))
        self.assertIsNone(extremes(to_long([]), "outdoor_bme280", "temperature"))

    def test_pressure_tendency_over_three_hours(self):
        def pressures(values):
            return to_long([parse_packet(packet(60 * h, "outdoor_bme280", pressure_hpa=v))
                            for h, v in enumerate(values)])
        falling = pressure_tendency(pressures([1015.0, 1014.0, 1013.0, 1012.5]))
        self.assertAlmostEqual(falling["change"], -2.5)
        self.assertEqual(falling["trend"], "falling")
        self.assertEqual(pressure_tendency(pressures([1015.0, 1015.2, 1015.4, 1015.9]))["trend"],
                         "steady")
        self.assertEqual(pressure_tendency(pressures([1010.0, 1011.0, 1012.0, 1013.0]))["trend"],
                         "rising")
        self.assertIsNone(pressure_tendency(pressures([1015.0, 1014.0])))

    def test_outdoor_chart_labels_min_max_and_latest(self):
        long = demo()
        figure = figures.outdoor_temperature_figure(long)
        texts = " ".join(str(t.text) for t in figure.data if t.text is not None)
        ext = extremes(long, "outdoor_bme280", "temperature")
        self.assertIn(f"max {ext['max']:.1f}", texts)
        self.assertIn(f"min {ext['min']:.1f}", texts)
        last = latest(long, "outdoor_bme280", "temperature")["value"]
        self.assertIn(f"{last:.1f} °C", texts)

    def test_pressure_chart_and_tile_show_the_tendency(self):
        long = demo()
        tendency = pressure_tendency(long)
        self.assertEqual(tendency["trend"], "falling")
        corner = [a.text for a in figures.pressure_figure(long).layout.annotations]
        self.assertTrue(any("in 3 h · falling" in text for text in corner))
        self.assertIn("falling", str(layout.pressure_tile(long)))
        self.assertIn("Needs 3 h", str(layout.pressure_tile(last_hours(long, 1))))


class FigureChecks(unittest.TestCase):
    def test_each_chart_has_one_unit_and_at_most_two_lines(self):
        long = demo()
        for make, unit in TIME_CHARTS:
            with self.subTest(chart=make.__name__):
                figure = make(long)
                self.assertEqual(figure.layout.yaxis.title.text, unit)
                lines = [t for t in figure.data if t.mode and "lines" in t.mode]
                self.assertLessEqual(len(lines), 2)

    def test_overview_compares_indoor_with_outdoor(self):
        names = [trace.name for trace in figures.overview_figure(demo()).data]
        self.assertEqual(names, ["Indoor", "Outdoor"])

    def test_co2_chart_draws_the_three_air_quality_bands(self):
        figure = figures.co2_figure(demo())
        self.assertEqual(len(figure.layout.shapes), 3)
        self.assertEqual([s.y0 for s in figure.layout.shapes][1:], [800.0, 1200.0])

    def test_colour_follows_the_sensor(self):
        long = demo()
        overview = {t.name: t.line.color for t in figures.overview_figure(long).data}
        indoor = figures.indoor_humidity_figure(long).data[0].line.color
        outdoor = figures.outdoor_temperature_figure(long).data[0].line.color
        self.assertEqual(overview["Indoor"], indoor)
        self.assertEqual(overview["Outdoor"], outdoor)
        self.assertNotEqual(indoor, outdoor)

    def test_comfort_map_marks_the_zone_and_the_latest_point(self):
        long = demo()
        figure = figures.comfort_figure(long)
        zone = figure.layout.shapes[0]
        self.assertEqual((zone.x0, zone.x1, zone.y0, zone.y1), (20.0, 24.0, 40.0, 60.0))
        now = figure.data[-1]
        last = sensor_table(long, "indoor_sht45").iloc[-1]
        self.assertEqual((now.x[0], now.y[0]), (last["temperature"], last["humidity"]))
        self.assertIn("(%)", figure.layout.yaxis.title.text)
        self.assertIn("(°C)", figure.layout.xaxis.title.text)

    def test_empty_data_shows_a_message(self):
        empty = to_long([])
        for make in [chart for chart, _ in TIME_CHARTS] + [figures.comfort_figure]:
            with self.subTest(chart=make.__name__):
                figure = make(empty)
                self.assertEqual(len(figure.data), 0)
                self.assertIn("No readings", figure.layout.annotations[0].text)


class SummaryChartChecks(unittest.TestCase):
    def test_co2_histogram_counts_every_reading_in_its_band_colour(self):
        values = [450, 520, 790, 810, 1150, 1250, 1900]
        long = to_long([parse_packet(packet(i, "indoor_scd41", co2_ppm=v))
                        for i, v in enumerate(values)])
        bars = figures.co2_histogram_figure(long).data[0]
        self.assertEqual(sum(bars.y), len(values))
        colour = dict(zip(bars.x, bars.marker.color))
        self.assertEqual(colour[450], figures.GOOD)
        self.assertEqual(colour[850], figures.WARNING)
        self.assertEqual(colour[1250], figures.CRITICAL)
        self.assertEqual(colour[750], figures.GOOD)

    def test_inside_outside_keeps_one_unit_per_panel(self):
        figure = figures.inside_outside_figure(demo())
        temperature, humidity = figure.data
        self.assertEqual(list(temperature.x), ["Indoor", "Outdoor"])
        self.assertTrue(all(text.endswith("°C") for text in temperature.text))
        self.assertTrue(all(text.endswith("%") for text in humidity.text))
        self.assertNotEqual(temperature.yaxis, humidity.yaxis)

    def test_summary_charts_without_data(self):
        for make in (figures.co2_histogram_figure, figures.inside_outside_figure):
            with self.subTest(chart=make.__name__):
                figure = make(to_long([]))
                self.assertEqual(len(figure.data), 0)
                self.assertIn("No readings", figure.layout.annotations[-1].text)


class TrendChecks(unittest.TestCase):
    def test_uses_the_team_functions_on_measured_values_only(self):
        from trend_analysis import moving_average
        raw = [packet(5 * i, "outdoor_ds18b20", temperature_c=v)
               for i, v in enumerate([4.0, 5.0, 6.0, 7.0])]
        raw.insert(2, packet(7, "outdoor_ds18b20", status="DROPOUT"))
        result = trend(to_long([parse_packet(p) for p in raw]), "outdoor_ds18b20|temperature", 2)
        self.assertEqual(result["values"], [4.0, 5.0, 6.0, 7.0])
        self.assertEqual(result["average"], moving_average([4.0, 5.0, 6.0, 7.0], 2))
        self.assertAlmostEqual(result["slope_per_hour"], 12.0)
        self.assertEqual(result["summary"]["count"], 4)

    def test_too_little_data_gives_no_trend(self):
        one = to_long([parse_packet(packet(0, "outdoor_bme280", pressure_hpa=1012.0))])
        result = trend(one, "outdoor_bme280|pressure", 5)
        self.assertIsNone(result["slope_per_hour"])
        self.assertEqual(result["fitted"], [])
        self.assertIn("Needs 2 readings", str(layout.trend_tiles(result)))
        self.assertIsNone(trend(to_long([]), "indoor_sht45|humidity", 5)["summary"]["mean"])
        with self.assertRaises(ValueError):
            trend(one, "nowhere|temperature", 5)

    def test_every_series_draws_three_lines_with_its_unit(self):
        long = demo()
        units = {"temperature": "°C", "humidity": "%", "co2": "ppm", "pressure": "hPa"}
        for key in TREND_SERIES:
            with self.subTest(series=key):
                figure = figures.trend_figure(trend(long, key, 15))
                self.assertEqual([t.name for t in figure.data],
                                 ["Readings", "Moving average · 15 readings", "Linear trend"])
                self.assertEqual(figure.layout.yaxis.title.text, units[key.split("|")[1]])

    def test_demo_co2_is_rising(self):
        tiles = str(layout.trend_tiles(trend(demo(), "indoor_scd41|co2", 15)))
        self.assertIn("Rising", tiles)
        self.assertIn("ppm/h", tiles)


class LayoutChecks(unittest.TestCase):
    def test_missing_values_are_a_dash_not_nan(self):
        only_dropout = to_long([parse_packet(
            {**packet(0, "outdoor_ds18b20", temperature_c=None), "status": "DROPOUT"})])
        text = "".join(str(part) for part in (
            layout.overview_tiles(only_dropout), layout.indoor_tiles(only_dropout),
            layout.air_tiles(only_dropout), layout.outdoor_tiles(only_dropout),
            layout.sensor_table(only_dropout), room_banner(only_dropout)))
        self.assertIn("—", text)
        self.assertNotIn("nan", text.lower().replace("dynamic", ""))
        self.assertIn("Comfort unknown", text)

    def test_banner_states_on_demo(self):
        text = str(room_banner(demo()))
        self.assertIn("Outside comfort zone", text)
        self.assertIn("Poor air", text)

    def test_share_bars_add_up_to_100_percent(self):
        counts = {"good": 1, "moderate": 2, "poor": 1}
        bar = layout.share_bar(counts, [("good", "Good", "good"),
                                        ("moderate", "Moderate", "moderate"),
                                        ("poor", "Poor", "poor")])
        widths = [float(seg.style["width"].rstrip("%")) for seg in bar.children[0].children]
        self.assertEqual(widths, [25.0, 50.0, 25.0])
        self.assertIn("No readings", str(layout.share_bar({"a": 0}, [("a", "A", "good")])))

    def test_sensor_table_lists_the_four_sensors(self):
        text = str(layout.sensor_table(demo()))
        for name in ("SHT45", "SCD41", "BME280", "DS18B20"):
            self.assertIn(name, text)
        rows = layout.sensor_table(demo()).children[1].children
        self.assertEqual(rows[3].children[5].children, "2")


class AppChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import dash_app
        cls.app = dash_app

    def test_page_never_imports_acquisition(self):
        code = ("import sys, dash_app; "
                "print(any(m in sys.modules for m in "
                "('simulation', 'sensors.virtual_nodes', 'sensors.physics', 'run_stream')))")
        result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True,
                                text=True, check=True)
        self.assertEqual(result.stdout.strip(), "False")

    def test_health_route(self):
        response = self.app.server.test_client().get("/healthz")
        self.assertEqual((response.status_code, response.get_data(as_text=True)), (200, "ok"))

    def test_header_has_a_clock(self):
        text = str(self.app.app.layout())
        for part in ("clock-time", "clock-date", "Smart Room "):
            self.assertIn(part, text)

    def test_only_the_open_tab_is_drawn(self):
        for tab, content in self.app.TAB_CONTENT.items():
            with self.subTest(tab=tab):
                outputs = self.app.update_room(0, str(DEMO_STREAM), "6", tab,
                                               "indoor_scd41|co2", 15)
                self.assertIn("Recorded data", str(outputs[0]))
                self.assertIsNone(outputs[1])
                self.assertEqual(outputs[2:4], ("22:00:00", "Wed 16 Dec · UTC · last reading"))
                drawn = {cid for (_, cid, _), value in zip(self.app.TARGETS, outputs[4:])
                         if value is not no_update}
                self.assertEqual(drawn, set(content))

    def test_failed_read_keeps_the_last_good_view(self):
        outputs = self.app.update_room(0, str(ROOT / "data" / "missing.jsonl"), "6", "overview")
        self.assertIn("keeping the last good view", str(outputs[1]))
        self.assertTrue(all(value is no_update for value in outputs[2:]))

    def test_pause_disables_the_timer_only(self):
        self.assertTrue(self.app.pause(["on"]))
        self.assertFalse(self.app.pause([]))


if __name__ == "__main__":
    unittest.main()
