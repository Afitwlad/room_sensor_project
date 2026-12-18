"""Dash layout: the page skeleton, one tab per topic, and the HTML tiles.

No data is read here. Each tab answers one question with a few tiles and at
most three simple charts.
"""
from dash import dcc, html

from sensor_calibration import MIN_PAIRS
from visualization.data import (CO2_GOOD_BELOW, CO2_POOR_ABOVE, COMFORT_HUMIDITY,
                                COMFORT_TEMPERATURE, INTERVALS, RATE_MINUTES, co2_band,
                                co2_rate, dropouts, extremes, in_comfort, latest,
                                minutes_until, pressure_tendency, time_in_states,
                                SMOOTHING, TREND_SERIES)

WINDOWS = {"1": 1.0, "6": 6.0, "24": 24.0, "all": None}
REFRESH_MS = 2000
GRAPH_CONFIG = {"displaylogo": False, "displayModeBar": False}

BAND_TEXT = {"good": ("●", "Good air"), "moderate": ("▲", "Moderate air"),
             "poor": ("■", "Poor air · ventilate")}

SENSORS = [
    ("indoor_sht45", "SHT45", "Sensirion SHT45", "Indoor"),
    ("indoor_scd41", "SCD41", "Sensirion SCD41", "Indoor"),
    ("outdoor_bme280", "BME280", "Bosch BME280", "Outdoor"),
    ("outdoor_ds18b20", "DS18B20", "DS18B20 probe", "Outdoor"),
]


def number(value, digits: int = 1, unit: str = "") -> str:
    """A missing value is written as a dash, never as 0 or nan."""
    if value is None:
        return "—"
    return f"{value:.{digits}f}{(' ' + unit) if unit else ''}"


def recency(reading: dict | None, sensor: str) -> str:
    """'SHT45 · 21:59 UTC · up to date' or '… · 4 min behind the stream'."""
    if reading is None:
        return f"{sensor} · no reading yet"
    stamp = f"{sensor} · {reading['time']:%H:%M} UTC"
    if not reading["late"]:
        return stamp + " · up to date"
    return stamp + f" · {reading['behind_seconds'] / 60:.0f} min behind the stream"


def value_of(reading: dict | None):
    return None if reading is None else reading["value"]


def scale(value, start: float, end: float, zones: list[tuple[float, float, str]],
          caption: str) -> html.Div:
    """A horizontal scale with coloured zones and a mark at the current value."""
    def percent(x):
        return max(0.0, min(100.0, (x - start) / (end - start) * 100))

    parts = [html.Div(className=f"scale-zone {kind}", style={
        "left": f"{percent(low)}%", "width": f"{percent(high) - percent(low)}%"})
        for low, high, kind in zones]
    if value is not None:
        parts.append(html.Div(className="scale-marker", style={"left": f"{percent(value)}%"}))
    return html.Div([html.Div(parts, className="scale"),
                     html.Div(caption, className="scale-text")])


def tile(label: str, value: str, foot: str, extra=None, accent: str = "") -> html.Div:
    return html.Div([
        html.Div(label, className="tile-label"),
        html.Div(value, className="tile-value"),
        html.Div(extra, className="tile-extra"),
        html.Div(foot, className="tile-foot"),
    ], className=f"tile {accent}".strip())


def detail(label: str, value: str) -> html.Div:
    return html.Div([html.Span(label), html.Strong(value)], className="detail")


def share_bar(counts: dict, segments: list[tuple[str, str, str]]) -> html.Div:
    """A 100 % bar with a small legend; each segment is (key, label, kind)."""
    total = sum(counts.values())
    if total == 0:
        return html.Div("No readings in this window yet", className="tile-note")
    bar, legend = [], []
    for key, label, kind in segments:
        share = 100.0 * counts[key] / total
        bar.append(html.Div(className=f"share-seg {kind}", style={"width": f"{share}%"},
                            title=f"{label}: {share:.1f} % ({counts[key]} readings)"))
        legend.append(html.Span([html.Span(className=f"key {kind}"),
                                 f"{label} {share:.0f} %"], className="share-key"))
    return html.Div([html.Div(bar, className="share-bar"),
                     html.Div(legend, className="share-legend")])


def chart(graph_id: str, wide: bool = False) -> html.Div:
    return html.Div(dcc.Graph(id=graph_id, config=GRAPH_CONFIG),
                    className="card wide" if wide else "card")


def indoor_temperature_tile(long) -> html.Div:
    t_in = latest(long, "indoor_sht45", "temperature")
    t_out = latest(long, "outdoor_bme280", "temperature")
    delta = None if t_in is None or t_out is None else t_in["value"] - t_out["value"]
    return tile("Indoor temperature", number(value_of(t_in), 1, "°C"), recency(t_in, "SHT45"), [
        scale(value_of(t_in), 14, 30, [(*COMFORT_TEMPERATURE, "comfort")],
              f"Comfort {COMFORT_TEMPERATURE[0]:g}–{COMFORT_TEMPERATURE[1]:g} °C"),
        detail("Indoor − outdoor", ("+" if delta and delta > 0 else "") + number(delta, 1, "°C")),
    ], accent="indoor")


def indoor_humidity_tile(long) -> html.Div:
    rh_in = latest(long, "indoor_sht45", "humidity")
    dew = latest(long, "indoor_sht45", "dew_point")
    return tile("Indoor humidity", number(value_of(rh_in), 0, "%"), recency(rh_in, "SHT45"), [
        scale(value_of(rh_in), 20, 80, [(*COMFORT_HUMIDITY, "comfort")],
              f"Comfort {COMFORT_HUMIDITY[0]:g}–{COMFORT_HUMIDITY[1]:g} %"),
        detail("Dew point", number(value_of(dew), 1, "°C")),
    ], accent="indoor")


def co2_tile(long) -> html.Div:
    co2 = latest(long, "indoor_scd41", "co2")
    band = co2_band(value_of(co2))
    return tile("CO₂", number(value_of(co2), 0, "ppm"), recency(co2, "SCD41"), [
        scale(value_of(co2), 400, 2000,
              [(400, CO2_GOOD_BELOW, "good"), (CO2_GOOD_BELOW, CO2_POOR_ABOVE, "moderate"),
               (CO2_POOR_ABOVE, 2000, "poor")],
              "Good < 800 · Moderate ≤ 1200 · Poor > 1200 ppm"),
        html.Div(f"{BAND_TEXT[band][0]} {BAND_TEXT[band][1]}" if band else "? Unknown",
                 className=f"badge {band or 'unknown'}"),
    ], accent="indoor")


def min_max(long, metric: str, digits: int, unit: str) -> str:
    ext = extremes(long, "outdoor_bme280", metric)
    if ext is None:
        return "—"
    return f"{ext['min']:.{digits}f} / {ext['max']:.{digits}f} {unit}"


def outdoor_temperature_tile(long) -> html.Div:
    t_out = latest(long, "outdoor_bme280", "temperature")
    probe = latest(long, "outdoor_ds18b20", "temperature")
    return tile("Outdoor temperature", number(value_of(t_out), 1, "°C"),
                recency(t_out, "BME280"), [
                    detail("Min / max", min_max(long, "temperature", 1, "°C")),
                    detail("DS18B20 probe", number(value_of(probe), 2, "°C")),
                ], accent="outdoor")


def outdoor_humidity_tile(long) -> html.Div:
    rh_out = latest(long, "outdoor_bme280", "humidity")
    return tile("Outdoor humidity", number(value_of(rh_out), 0, "%"), recency(rh_out, "BME280"),
                [detail("Min / max", min_max(long, "humidity", 0, "%"))], accent="outdoor")


def pressure_tile(long) -> html.Div:
    pressure = latest(long, "outdoor_bme280", "pressure")
    tendency = pressure_tendency(long)
    if tendency is None:
        change = html.Div("? Needs 3 h of data", className="badge unknown")
    else:
        arrow = {"rising": "▲", "falling": "▼", "steady": "▶"}[tendency["trend"]]
        change = html.Div(f"{arrow} {tendency['change']:+.1f} hPa in 3 h · {tendency['trend']}",
                          className="badge info")
    return tile("Pressure", number(value_of(pressure), 1, "hPa"), recency(pressure, "BME280"),
                [change, detail("Min / max", min_max(long, "pressure", 1, "hPa"))],
                accent="outdoor")


def comfort_share_tile(long) -> html.Div:
    counts = time_in_states(long)["comfort"]
    total = sum(counts.values())
    inside = 100.0 * counts["inside"] / total if total else None
    return tile("Time in comfort", number(inside, 0, "%"), "share of readings in this window",
                share_bar(counts, [("inside", "Inside", "good"),
                                   ("outside", "Outside", "serious")]), accent="indoor")


def air_share_tile(long) -> html.Div:
    counts = time_in_states(long)["co2"]
    total = sum(counts.values())
    good = 100.0 * counts["good"] / total if total else None
    return tile("Time with good air", number(good, 0, "%"), "share of readings in this window",
                share_bar(counts, [("good", "Good", "good"), ("moderate", "Moderate", "moderate"),
                                   ("poor", "Poor", "poor")]), accent="indoor")


def ventilation_tile(long) -> html.Div:
    """CO2 rate and the time left until 1200 ppm."""
    current = value_of(latest(long, "indoor_scd41", "co2"))
    rate = co2_rate(long)
    left = minutes_until(current, rate)
    if current is None or rate is None:
        outlook, kind = "? Not enough CO₂ data", "unknown"
    elif current > CO2_POOR_ABOVE:
        outlook, kind = "■ Above 1200 ppm · open a window", "poor"
    elif left is not None and left <= 30:
        outlook, kind = f"▲ 1200 ppm in about {left:.0f} min", "moderate"
    elif left is not None:
        outlook, kind = f"● 1200 ppm in about {left / 60:.1f} h", "good"
    else:
        outlook, kind = "● CO₂ is not rising", "good"
    sign = "+" if rate is not None and rate > 0 else ""
    return tile("Ventilation advisor", f"{sign}{number(rate, 0, 'ppm/h')}",
                f"CO₂ trend over the last {RATE_MINUTES} min", [
                    html.Div(outlook, className=f"badge {kind}"),
                ], accent="indoor")


def data_quality_tile(long) -> html.Div:
    lost = dropouts(long, "outdoor_ds18b20")
    last = f" · last at {lost['times'][-1]:%H:%M} UTC" if lost["times"] else ""
    return tile("Lost probe readings", str(lost["lost"]), f"DS18B20{last}", [
        detail("Readings in window", str(lost["total"])),
        detail("Lost", number(lost["percent"], 1, "%")),
    ], accent="health")


def sensor_table(long) -> html.Table:
    """One row per sensor: where, how often, last reading, status."""
    rows = []
    for sensor_id, name, model, where in SENSORS:
        reading = latest(long, sensor_id, "temperature")
        if reading is None:
            last, state, kind = "—", "no data", "unknown"
        else:
            last = f"{reading['time']:%H:%M} UTC"
            state, kind = ("late", "moderate") if reading["late"] else ("up to date", "good")
        lost = dropouts(long, sensor_id)
        rows.append(html.Tr([
            html.Td([html.Strong(name), html.Div(model, className="muted")]),
            html.Td(where), html.Td(f"every {INTERVALS[sensor_id] // 60} min"),
            html.Td(last), html.Td(str(lost["total"])), html.Td(str(lost["lost"])),
            html.Td(html.Span(state, className=f"badge {kind}")),
        ]))
    head = html.Tr([html.Th(text) for text in
                    ("Sensor", "Where", "Sampling", "Last reading", "Readings", "Lost", "Status")])
    return html.Table([html.Thead(head), html.Tbody(rows)], className="sensor-table")


FIELD_NAMES = {"temperature_c": ("Temperature", "°C"), "humidity_rh": ("Humidity", "%")}


def newest_value(packets: list[dict], sensor_id: str, field: str) -> float | None:
    for packet in reversed(packets):
        if packet["sensor_id"] == sensor_id and packet.get(field) is not None:
            return packet[field]
    return None


def calibration_table(fit: dict | None, raw: list[dict], calibrated: list[dict]) -> list:
    """Each sensor's correction against the reference of its zone, and its effect now.

    fit is None for the Demo recording, which is shown as it was recorded.
    """
    if fit is None:
        return [
            html.H3("Calibration", className="card-title"),
            html.P("Calibration applies to Live data only. The Demo recording is shown "
                   "exactly as it was recorded.", className="note"),
        ]
    names = {sensor_id: name for sensor_id, name, _, _ in SENSORS}
    rows = []
    for sensor_id, fields in fit["coefficients"].items():
        for field, c in fields.items():
            label, unit = FIELD_NAMES.get(field, (field, ""))
            before = newest_value(raw, sensor_id, field)
            after = newest_value(calibrated, sensor_id, field)
            rows.append(html.Tr([
                html.Td(html.Strong(names.get(sensor_id, sensor_id))), html.Td(label),
                html.Td(names.get(c["reference"], c["reference"])),
                html.Td(f"{c['offset']:+.2f} {unit}"), html.Td(str(c["pairs"])),
                html.Td(number(before, 2, unit)), html.Td(number(after, 2, unit)),
                html.Td(html.Span("applied", className="badge good")),
            ]))
    for s in fit["skipped"]:
        label, unit = FIELD_NAMES.get(s["field"], (s["field"], ""))
        rows.append(html.Tr([
            html.Td(html.Strong(names.get(s["sensor_id"], s["sensor_id"]))), html.Td(label),
            html.Td("—"), html.Td("—"), html.Td(f"{s['pairs']} of {MIN_PAIRS}"),
            html.Td(number(newest_value(raw, s["sensor_id"], s["field"]), 2, unit)),
            html.Td("—"),
            html.Td(html.Span("waiting for data", className="badge unknown",
                              title=s["reason"])),
        ]))
    head = html.Tr([html.Th(text) for text in
                    ("Sensor", "Measure", "Reference", "Correction", "Pairs",
                     "Latest raw", "Latest calibrated", "Status")])
    return [
        html.H3("Calibration", className="card-title"),
        html.Table([html.Thead(head), html.Tbody(rows)], className="sensor-table"),
        html.P("Every tab shows calibrated Live readings: value + correction. Each correction is "
               "the median difference from the reference sensor of the same zone at the same "
               "times, in this run. The stream file itself is not changed.", className="note"),
    ]


def room_banner(long) -> list:
    """Three chips: comfort, air quality and window condensation."""
    t_in = value_of(latest(long, "indoor_sht45", "temperature"))
    rh_in = value_of(latest(long, "indoor_sht45", "humidity"))
    dew = value_of(latest(long, "indoor_sht45", "dew_point"))
    t_out = value_of(latest(long, "outdoor_bme280", "temperature"))
    band = co2_band(value_of(latest(long, "indoor_scd41", "co2")))

    comfort = in_comfort(t_in, rh_in)
    chips = [
        html.Div("? Comfort unknown", className="chip unknown") if comfort is None else
        html.Div("✓ Inside comfort zone", className="chip good") if comfort else
        html.Div("✗ Outside comfort zone", className="chip poor"),
        html.Div(f"{BAND_TEXT[band][0]} {BAND_TEXT[band][1]}", className=f"chip {band}")
        if band else html.Div("? Air quality unknown", className="chip unknown"),
    ]
    if dew is None or t_out is None:
        chips.append(html.Div("? Condensation unknown", className="chip unknown"))
    elif t_out < dew:
        chips.append(html.Div("▲ Condensation risk on cold windows", className="chip moderate",
                              title=f"Outside {t_out:.1f} °C < indoor dew point {dew:.1f} °C"))
    else:
        chips.append(html.Div("✓ No condensation on windows", className="chip good"))
    return chips


def trend_tiles(result: dict) -> list:
    """Latest, mean, smoothed value and slope of the chosen series."""
    unit = {"C": "°C"}.get(result["unit"], result["unit"])
    digits = 0 if result["unit"] in ("ppm", "%") else 1
    summary, values = result["summary"], result["values"]
    last_time = f"{result['times'][-1]:%H:%M} UTC" if values else "no reading yet"
    slope = result["slope_per_hour"]
    if slope is None:
        direction = html.Div("? Needs 2 readings", className="badge unknown")
    else:
        spread = (summary["maximum"] - summary["minimum"]) or 1.0
        word = "steady" if abs(slope) < 0.1 * spread else ("rising" if slope > 0 else "falling")
        arrow = {"rising": "▲", "falling": "▼", "steady": "▶"}[word]
        direction = html.Div(f"{arrow} {word.capitalize()}", className="badge info")
    return [
        tile("Latest", number(values[-1] if values else None, digits, unit), last_time),
        tile("Mean", number(summary["mean"], digits, unit), "in this window", [
            detail("Min / max", f"{number(summary['minimum'], digits)} / "
                                f"{number(summary['maximum'], digits)} {unit}")]),
        tile("Moving average", number(result["average"][-1] if values else None, digits, unit),
             f"mean of the last {result['samples']} readings"),
        tile("Trend", number(slope, digits + 1, f"{unit}/h"),
             "describes this window · not a forecast", [direction]),
    ]


def overview_tiles(long) -> list:
    return [indoor_temperature_tile(long), indoor_humidity_tile(long), co2_tile(long),
            outdoor_temperature_tile(long)]


def indoor_tiles(long) -> list:
    return [indoor_temperature_tile(long), indoor_humidity_tile(long), comfort_share_tile(long)]


def air_tiles(long) -> list:
    return [co2_tile(long), ventilation_tile(long), air_share_tile(long)]


def outdoor_tiles(long) -> list:
    return [outdoor_temperature_tile(long), outdoor_humidity_tile(long), pressure_tile(long)]


def data_clock(packets: list[dict]) -> tuple[str, str]:
    """Clock text from the newest packet: (time, date line). Nothing is invented without data."""
    if not packets:
        return "--:--:--", "No data yet"
    newest = max(packet["time"] for packet in packets)
    return f"{newest:%H:%M:%S}", f"{newest:%a %d %b} · UTC · last reading"


def status_pill(level: str, text: str) -> html.Div:
    return html.Div([html.Span(className="dot"), text], className=f"pill {level}")


def tab(label: str, value: str, children) -> dcc.Tab:
    return dcc.Tab(label=label, value=value, children=html.Div(children, className="tab-body"),
                   className="tab", selected_className="tab selected")


def build_layout(stream_options: list[dict]) -> html.Div:
    controls = html.Div([
        html.Div(id="live-pill"),
        dcc.RadioItems(id="stream-source", options=stream_options, inline=True,
                       value=stream_options[0]["value"] if stream_options else None,
                       className="pill-toggle"),
        dcc.Dropdown(id="window", value="6", clearable=False, searchable=False,
                     className="compact-dropdown",
                     options=[{"label": "Last 1 h", "value": "1"},
                              {"label": "Last 6 h", "value": "6"},
                              {"label": "Last 24 h", "value": "24"},
                              {"label": "All data", "value": "all"}]),
        dcc.Checklist(id="pause", options=[{"label": "⏸ Pause", "value": "on"}], value=[],
                      className="pause-toggle"),
    ], className="top-controls")

    brand = html.Div([
        html.Div(className="logo", **{"aria-hidden": "true"}),
        html.Div([
            html.Span("Team 4 · Room sensor project", className="eyebrow"),
            html.H1(["Smart Room ", html.Span("Monitor", className="accent")]),
            html.Span("Indoor and outdoor conditions from four virtual sensors · read-only",
                      className="subtitle"),
        ]),
    ], className="brand")

    clock = html.Div([
        html.Div("--:--:--", id="clock-time", className="clock-time"),
        html.Div("No data yet", id="clock-date", className="clock-date"),
    ], className="clock", title="Time of the newest reading in the stream (UTC)")

    header = html.Header([brand, html.Div([clock, controls], className="top-right")],
                         className="topbar")

    tabs = dcc.Tabs(id="tabs", value="overview", className="tabs", children=[
        tab("Overview", "overview", [
            html.Div(id="ov-banner", className="banner"),
            html.Div(id="ov-tiles", className="tiles"),
            html.Div([chart("g-overview"), chart("g-in-out")], className="charts split"),
        ]),
        tab("Indoor", "indoor", [
            html.Div(id="in-tiles", className="tiles"),
            html.Div([chart("g-in-temp"), chart("g-in-hum")], className="charts"),
            html.Div([chart("g-comfort")], className="charts single"),
        ]),
        tab("Air quality", "air", [
            html.Div(id="air-tiles", className="tiles"),
            chart("g-co2", wide=True),
            chart("g-co2-hist", wide=True),
        ]),
        tab("Outdoor", "outdoor", [
            html.Div(id="out-tiles", className="tiles"),
            chart("g-out-temp", wide=True),
            html.Div([chart("g-out-hum"), chart("g-pressure")], className="charts"),
        ]),
        tab("Sensors", "sensors", [
            html.Div([html.Div(id="sensor-table", className="card table-card"),
                      html.Div(id="quality-tile")], className="sensor-row"),
            html.Div(id="calibration-table", className="card table-card calibration-card"),
        ]),
        tab("Trends", "trends", [
            html.Div([
                dcc.Dropdown(id="trend-series", value="indoor_scd41|co2", clearable=False,
                             searchable=False, className="series-dropdown",
                             options=[{"label": label, "value": key}
                                      for key, label in TREND_SERIES.items()]),
                html.Span("Smoothing", className="inline-label"),
                dcc.RadioItems(id="trend-samples", value=15, inline=True,
                               className="pill-toggle",
                               options=[{"label": f"{n} readings", "value": n}
                                        for n in SMOOTHING]),
            ], className="trend-controls"),
            html.Div(id="trend-tiles", className="tiles"),
            chart("g-trend", wide=True),
            html.P("Moving average and linear trend are calculated with the team's "
                   "trend_analysis functions. Lost readings are skipped, not filled in.",
                   className="note"),
        ]),
    ])

    return html.Div([
        html.Main([header, html.Div(id="read-problem"), tabs], className="page"),
        dcc.Interval(id="tick", interval=REFRESH_MS),
    ])
