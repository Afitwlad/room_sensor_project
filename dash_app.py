"""Read-only Plotly + Dash dashboard for the virtual room sensors.

Run:  python dash_app.py            then open http://127.0.0.1:8050
Data: python -m sensors.virtual_nodes   (writes data/live_stream.jsonl)

This page never imports a generator or starts acquisition. Each refresh re-reads
the bounded end of the stream file; a failed read keeps the last good view.
The readings are calibrated as they are read (sensor_calibration.py): each sensor is
compared with the reference of its zone in the same run, and nothing is written back.
Settings (environment): DASH_STREAM_PATH, DASH_HOST, DASH_PORT, DASH_URL_BASE.
"""
from datetime import datetime, timezone
import os
from pathlib import Path

from dash import Dash, Input, Output, html, no_update

from sensor_calibration import calibrate_packets, fit_calibration

from visualization import figures
from visualization.data import (DEMO_STREAM, keep_latest_run, last_hours, read_stream_tail,
                                stream_freshness, stream_sources, to_long, trend)
from visualization import layout
from visualization.layout import WINDOWS, build_layout, status_pill

ROOT = Path(__file__).resolve().parent

app = Dash(__name__, title="Smart room monitor",
           assets_folder=str(ROOT / "visualization" / "assets"),
           url_base_pathname=os.environ.get("DASH_URL_BASE", "/"))
server = app.server


@server.route("/healthz")
def health():
    """For the Docker healthcheck: the web server answers (says nothing about data)."""
    return "ok"


def serve_layout():
    """Called on every page load, so a reload rescans the available files."""
    streams = [{"label": "Demo" if p == DEMO_STREAM else "Live", "value": str(p)}
               for p in stream_sources()]
    return build_layout(streams)


app.layout = serve_layout


def warning(text: str) -> html.Div:
    return html.Div(text, className="alert")


@app.callback(Output("tick", "disabled"), Input("pause", "value"))
def pause(value):
    """Pausing stops browser reads only; the sensors keep writing."""
    return bool(value)


TAB_CONTENT = {
    "overview": {
        "ov-banner": ("children", layout.room_banner),
        "ov-tiles": ("children", layout.overview_tiles),
        "g-overview": ("figure", figures.overview_figure),
        "g-in-out": ("figure", figures.inside_outside_figure),
    },
    "indoor": {
        "in-tiles": ("children", layout.indoor_tiles),
        "g-in-temp": ("figure", figures.indoor_temperature_figure),
        "g-in-hum": ("figure", figures.indoor_humidity_figure),
        "g-comfort": ("figure", figures.comfort_figure),
    },
    "air": {
        "air-tiles": ("children", layout.air_tiles),
        "g-co2": ("figure", figures.co2_figure),
        "g-co2-hist": ("figure", figures.co2_histogram_figure),
    },
    "outdoor": {
        "out-tiles": ("children", layout.outdoor_tiles),
        "g-out-temp": ("figure", figures.outdoor_temperature_figure),
        "g-out-hum": ("figure", figures.outdoor_humidity_figure),
        "g-pressure": ("figure", figures.pressure_figure),
    },
    "sensors": {
        "sensor-table": ("children", layout.sensor_table),
        "quality-tile": ("children", layout.data_quality_tile),
        "calibration-table": ("children", layout.calibration_table),
    },
    "trends": {
        "trend-tiles": ("children", layout.trend_tiles),
        "g-trend": ("figure", figures.trend_figure),
    },
}
TARGETS = [(tab, cid, prop) for tab, items in TAB_CONTENT.items()
           for cid, (prop, _) in items.items()]


@app.callback(
    Output("live-pill", "children"), Output("read-problem", "children"),
    Output("clock-time", "children"), Output("clock-date", "children"),
    *[Output(cid, prop) for _, cid, prop in TARGETS],
    Input("tick", "n_intervals"), Input("stream-source", "value"), Input("window", "value"),
    Input("tabs", "value"), Input("trend-series", "value"), Input("trend-samples", "value"),
    Input("calibration", "value"),
)
def update_room(_tick, source, window, active, trend_series="indoor_scd41|co2",
                trend_samples=15, calibration="calibrated"):
    """Read once, then draw only the open tab; the others keep their last view."""
    unchanged = [no_update] * len(TARGETS)
    if not source:
        return (status_pill("info", "No stream"),
                warning("No sensor stream found. Start: python -m sensors.virtual_nodes"),
                *layout.data_clock([]), *unchanged)
    path = Path(source)
    try:
        packets = keep_latest_run(read_stream_tail(path))
        level, text = stream_freshness(path, datetime.now(timezone.utc),
                                       demo=path.resolve() == DEMO_STREAM.resolve())
    except (OSError, ValueError) as error:
        return (status_pill("warning", "Read failed"),
                warning(f"Stream unavailable, keeping the last good view. {error}"),
                no_update, no_update, *unchanged)
    clock = layout.data_clock(packets)
    if active not in TAB_CONTENT:
        return status_pill(level, text), None, *clock, *unchanged
    fit = fit_calibration(packets)
    applied = calibration == "calibrated"
    if applied:
        packets = calibrate_packets(packets, fit["coefficients"])
    view = last_hours(to_long(packets), WINDOWS[window])
    if active == "trends":
        view = trend(view, trend_series, int(trend_samples))
    inputs = {"calibration-table": (fit, applied)}
    content = TAB_CONTENT[active]
    values = [content[cid][1](*inputs.get(cid, (view,))) if tab == active else no_update
              for tab, cid, _ in TARGETS]
    return status_pill(level, text), None, *clock, *values


if __name__ == "__main__":
    app.run(host=os.environ.get("DASH_HOST", "127.0.0.1"),
            port=int(os.environ.get("DASH_PORT", "8050")), debug=False)
