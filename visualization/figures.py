"""Plotly figures, kept simple: one or two lines per chart, one unit per y axis.

Colours follow the sensor (never its position), so a hidden line never repaints
the others. The palette order passed a colour-blind check (adjacent CVD ΔE ≥ 8).
"""
import math

import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from visualization.data import (CO2_GOOD_BELOW, CO2_POOR_ABOVE, COMFORT_HUMIDITY,
                                COMFORT_TEMPERATURE, co2_band, dropouts, extremes, latest,
                                pressure_tendency, sensor_table, series)

DISPLAY_UNITS = {"C": "°C", "%": "%", "ppm": "ppm", "hPa": "hPa"}

ORANGE, BLUE, AQUA = "#f47230", "#257de0", "#00b894"
COLOURS = {"indoor_sht45": ORANGE, "indoor_scd41": ORANGE,
           "outdoor_bme280": BLUE, "outdoor_ds18b20": AQUA}

GOOD, WARNING, CRITICAL = "#0aac23", "#fbb315", "#dc3c3d"
COMFORT_FILL = "#bfe3d2"

INK = "#16323b"
MUTED = "#526a73"
GRID = "#e3eaec"
AXIS = "#b5c6cb"
FONT = "Bahnschrift, 'DIN Alternate', 'Segoe UI', system-ui, sans-serif"


TIME_AXIS_MARGIN = 56
TITLED_AXIS_MARGIN = 72


def x_title(figure: go.Figure, text: str) -> None:
    """An x-axis title in a fixed bottom margin.

    With automatic margins Plotly can leave the title where it was before a
    redraw moved the axis, so the margin is set here instead.
    """
    figure.update_layout(margin={"b": TITLED_AXIS_MARGIN})
    figure.update_xaxes(title={"text": text, "standoff": 8})


def base_figure(title: str, y_title: str, key: str, height: int = 320) -> go.Figure:
    """Shared layout. `uirevision` keeps zoom and legend clicks across refreshes."""
    figure = go.Figure()
    figure.update_layout(
        title={"text": title, "font": {"size": 17, "color": INK}, "x": 0,
               "xref": "paper", "y": 0.95},
        template="plotly_white", height=height, uirevision=key, showlegend=False,
        font={"family": FONT, "color": MUTED, "size": 13},
        hovermode="x unified", hoverlabel={"font": {"family": FONT}},
        margin={"l": 60, "r": 24, "t": 64, "b": TIME_AXIS_MARGIN},
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="#ffffff",
    )
    figure.update_xaxes(showgrid=False, linecolor=AXIS, ticks="outside",
                        tickcolor=AXIS, title=None, automargin=False)
    figure.update_yaxes(title=y_title, gridcolor=GRID, zeroline=False, linecolor=AXIS)
    return figure


def empty_message(figure: go.Figure, text: str = "No readings in this window yet") -> go.Figure:
    figure.add_annotation(text=text, showarrow=False, xref="paper", yref="paper",
                          x=0.5, y=0.5, font={"size": 15, "color": MUTED})
    figure.update_xaxes(visible=False)
    figure.update_yaxes(visible=False)
    return figure


def add_line(figure: go.Figure, long: pd.DataFrame, sensor_id: str, metric: str,
             name: str, markers: bool = False, colour: str | None = None) -> bool:
    """Add one series; a lost reading stays a visible gap. False when there is no data."""
    data = series(long, sensor_id, metric)
    if data["value"].notna().sum() == 0:
        return False
    unit = DISPLAY_UNITS[data["unit"].iloc[0]]
    figure.add_trace(go.Scatter(
        x=data["time"], y=data["value"], name=name,
        mode="lines+markers" if markers else "lines",
        line={"color": colour or COLOURS[sensor_id], "width": 2},
        marker={"size": 6, "line": {"color": "#ffffff", "width": 1}},
        connectgaps=False,
        hovertemplate=f"%{{y:.1f}} {unit}<extra>{name}</extra>",
    ))
    return True


def comfort_band(figure: go.Figure, low: float, high: float) -> None:
    figure.add_hrect(y0=low, y1=high, fillcolor=COMFORT_FILL, opacity=0.35,
                     line_width=0, layer="below")


def line_chart(long: pd.DataFrame, lines: list[tuple], title: str, y_title: str, key: str,
               band: tuple | None = None, height: int = 320) -> go.Figure:
    """One or two lines. With two, a small legend names them."""
    figure = base_figure(title, y_title, key, height)
    drawn = [add_line(figure, long, *line) for line in lines]
    if not any(drawn):
        return empty_message(figure)
    if band:
        comfort_band(figure, *band)
    if len(lines) > 1:
        figure.update_layout(showlegend=True, margin={"t": 84},
                             legend={"orientation": "h", "y": 1.02, "yanchor": "bottom",
                                     "x": 0, "font": {"color": INK}})
    return figure


def overview_figure(long: pd.DataFrame) -> go.Figure:
    """How much warmer is it inside than outside?"""
    return line_chart(long, [("indoor_sht45", "temperature", "Indoor"),
                             ("outdoor_bme280", "temperature", "Outdoor", True)],
                      "Temperature · indoor vs outdoor", "°C", "overview",
                      band=COMFORT_TEMPERATURE, height=360)


def indoor_temperature_figure(long: pd.DataFrame) -> go.Figure:
    return line_chart(long, [("indoor_sht45", "temperature", "SHT45")],
                      "Indoor temperature", "°C", "in-temp", band=COMFORT_TEMPERATURE)


def indoor_humidity_figure(long: pd.DataFrame) -> go.Figure:
    return line_chart(long, [("indoor_sht45", "humidity", "SHT45")],
                      "Indoor humidity", "%", "in-hum", band=COMFORT_HUMIDITY)


def outdoor_figure(long: pd.DataFrame, metric: str, title: str, unit: str, key: str,
                   digits: int = 1, area: bool = False, limits: tuple | None = None,
                   height: int = 320) -> go.Figure:
    """One smooth BME280 line, labelled at its minimum, maximum and latest value."""
    figure = base_figure(title, unit, key, height)
    figure.update_layout(margin={"r": 84})
    data = series(long, "outdoor_bme280", metric)
    measured = data.dropna(subset=["value"])
    if measured.empty:
        return empty_message(figure)
    figure.add_trace(go.Scatter(
        x=data["time"], y=data["value"], name="BME280", mode="lines", connectgaps=False,
        line={"color": BLUE, "width": 2.5, "shape": "spline", "smoothing": 0.6},
        fill="tozeroy" if area else None, fillcolor="rgba(37, 125, 224, 0.10)",
        hovertemplate=f"%{{y:.{digits}f}} {unit}<extra>BME280</extra>"))

    ext = extremes(long, "outdoor_bme280", metric)
    marks = [("max", ext["max_time"], ext["max"], "top center"),
             ("min", ext["min_time"], ext["min"], "bottom center")]
    if ext["min_time"] == ext["max_time"]:
        marks = marks[:1]
    for label, time, value, position in marks:
        figure.add_trace(go.Scatter(
            x=[time], y=[value], mode="markers+text", text=[f"{label} {value:.{digits}f}"],
            textposition=position, textfont={"color": MUTED, "size": 12}, cliponaxis=False,
            marker={"size": 8, "color": "#ffffff", "line": {"color": BLUE, "width": 2}},
            hoverinfo="skip"))
    last = measured.iloc[-1]
    figure.add_trace(go.Scatter(
        x=[last["time"]], y=[last["value"]], mode="markers+text",
        text=[f"  {last['value']:.{digits}f} {unit}"], textposition="middle right",
        textfont={"color": INK, "size": 14}, cliponaxis=False,
        marker={"size": 11, "color": BLUE, "line": {"color": "#ffffff", "width": 3}},
        hoverinfo="skip"))

    span = max(ext["max"] - ext["min"], 10 ** -digits)
    low, high = ext["min"] - 0.3 * span, ext["max"] + 0.3 * span
    if limits:
        low, high = max(limits[0], low), min(limits[1], high)
    figure.update_yaxes(range=[low, high], tickformat=f".{digits}f")
    return figure


def outdoor_temperature_figure(long: pd.DataFrame) -> go.Figure:
    return outdoor_figure(long, "temperature", "Outdoor temperature", "°C", "out-temp",
                          height=340)


def outdoor_humidity_figure(long: pd.DataFrame) -> go.Figure:
    return outdoor_figure(long, "humidity", "Outdoor humidity", "%", "out-hum", digits=0,
                          area=True, limits=(0, 100))


def pressure_figure(long: pd.DataFrame) -> go.Figure:
    """Pressure with its 3-hour tendency written in the corner."""
    figure = outdoor_figure(long, "pressure", "Barometric pressure", "hPa", "pressure")
    tendency = pressure_tendency(long)
    if tendency:
        arrow = {"rising": "▲", "falling": "▼", "steady": "▶"}[tendency["trend"]]
        figure.add_annotation(
            text=f"{arrow} {tendency['change']:+.1f} hPa in {tendency['hours']:g} h · "
                 f"{tendency['trend']}", xref="paper", x=1, xanchor="right", yref="paper",
            y=1.06, yanchor="bottom", showarrow=False, font={"size": 13, "color": INK})
    return figure


def co2_figure(long: pd.DataFrame) -> go.Figure:
    """CO2 on top of three coloured air-quality bands."""
    figure = base_figure("CO₂ · indoor air quality", "ppm", "co2", height=380)
    figure.update_layout(margin={"r": 90})
    data = series(long, "indoor_scd41", "co2").dropna(subset=["value"])
    if data.empty:
        return empty_message(figure)
    top = max(1600.0, float(data["value"].max()) * 1.05)
    bottom = min(400.0, float(data["value"].min()) * 0.95)
    for low, high, colour, label in [(bottom, CO2_GOOD_BELOW, GOOD, "Good"),
                                     (CO2_GOOD_BELOW, CO2_POOR_ABOVE, WARNING, "Moderate"),
                                     (CO2_POOR_ABOVE, top, CRITICAL, "Poor")]:
        figure.add_hrect(y0=low, y1=high, fillcolor=colour, opacity=0.12,
                         line_width=0, layer="below")
        figure.add_annotation(text=label, xref="paper", x=1.01, xanchor="left",
                              y=(low + high) / 2, showarrow=False,
                              font={"size": 12, "color": INK})
    figure.add_trace(go.Scatter(
        x=data["time"], y=data["value"], name="SCD41", mode="lines",
        line={"color": INK, "width": 2}, hovertemplate="%{y:.0f} ppm<extra>SCD41</extra>"))
    figure.update_yaxes(range=[bottom, top])
    return figure


def co2_histogram_figure(long: pd.DataFrame, width: float = 100.0) -> go.Figure:
    """How the window's CO2 readings are spread, in 100 ppm bins coloured by band.

    The SCD41 reads once a minute, so a count of readings is also a count of minutes.
    """
    figure = base_figure("How often · CO₂ levels in this window", "readings", "co2-hist",
                         height=340)
    figure.update_layout(hovermode="closest", bargap=0.08)
    x_title(figure, "CO₂ (ppm)")
    values = series(long, "indoor_scd41", "co2")["value"].dropna()
    if values.empty:
        return empty_message(figure)
    start = math.floor(values.min() / width) * width
    edges = [start + width * i for i in range(int((values.max() - start) // width) + 2)]
    counts = pd.cut(values, edges, right=False).value_counts(sort=False)
    lows = edges[:-1]
    band_colour = {"good": GOOD, "moderate": WARNING, "poor": CRITICAL}
    colours = [band_colour[co2_band(low + width / 2)] for low in lows]
    figure.add_trace(go.Bar(
        x=[low + width / 2 for low in lows], y=list(counts), width=width * 0.92,
        marker={"color": colours, "line": {"width": 0}},
        customdata=[[low, low + width] for low in lows],
        hovertemplate="%{customdata[0]:.0f}–%{customdata[1]:.0f} ppm: "
                      "%{y} readings<extra></extra>"))
    for limit in (CO2_GOOD_BELOW, CO2_POOR_ABOVE):
        figure.add_vline(x=limit, line={"color": MUTED, "width": 1, "dash": "dot"})
    left, right = min(start, 400.0), edges[-1]
    for text, low, high in (("Good", left, CO2_GOOD_BELOW),
                            ("Moderate", CO2_GOOD_BELOW, CO2_POOR_ABOVE),
                            ("Poor", CO2_POOR_ABOVE, right)):
        low, high = max(low, left), min(high, right)
        if high > low:
            figure.add_annotation(text=text, x=(low + high) / 2, yref="paper", y=1.0,
                                  yanchor="bottom", showarrow=False,
                                  font={"size": 12, "color": INK})
    figure.update_xaxes(range=[left, right])
    return figure


def inside_outside_figure(long: pd.DataFrame) -> go.Figure:
    """Latest indoor and outdoor values side by side; one panel per unit, never mixed."""
    figure = make_subplots(rows=1, cols=2, subplot_titles=("Temperature · °C", "Humidity · %"),
                           horizontal_spacing=0.16)
    figure.update_layout(
        title={"text": "Now · indoor vs outdoor", "font": {"size": 17, "color": INK}, "x": 0,
               "xref": "paper", "y": 0.95},
        template="plotly_white", height=320, showlegend=False, uirevision="in-out",
        font={"family": FONT, "color": MUTED, "size": 13}, hovermode="closest",
        margin={"l": 44, "r": 16, "t": 84, "b": 36}, bargap=0.35,
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="#ffffff")
    figure.update_annotations(font={"size": 13, "color": MUTED})
    figure.update_yaxes(gridcolor=GRID, zeroline=True, zerolinecolor=AXIS)
    figure.update_xaxes(linecolor=AXIS, tickfont={"color": INK}, automargin=False)
    panels = [(1, "temperature", "°C", 1, COMFORT_TEMPERATURE),
              (2, "humidity", "%", 0, COMFORT_HUMIDITY)]
    shown = False
    for col, metric, unit, digits, (low, high) in panels:
        readings = [("Indoor", latest(long, "indoor_sht45", metric), ORANGE),
                    ("Outdoor", latest(long, "outdoor_bme280", metric), BLUE)]
        readings = [(name, r["value"], colour) for name, r, colour in readings if r]
        if not readings:
            continue
        shown = True
        figure.add_hrect(y0=low, y1=high, row=1, col=col, fillcolor=COMFORT_FILL,
                         opacity=0.5, line_width=0, layer="below")
        figure.add_trace(go.Bar(
            x=[name for name, _, _ in readings], y=[value for _, value, _ in readings],
            marker={"color": [colour for _, _, colour in readings], "line": {"width": 0}},
            text=[f"{value:.{digits}f} {unit}" for _, value, _ in readings],
            textposition="outside", cliponaxis=False, textfont={"color": INK, "size": 14},
            hovertemplate=f"%{{x}}: %{{y:.{digits}f}} {unit}<extra></extra>"), row=1, col=col)
    if not shown:
        return empty_message(figure)
    figure.update_yaxes(range=[0, 100], row=1, col=2)
    temperatures = [r["value"] for r in (latest(long, "indoor_sht45", "temperature"),
                                         latest(long, "outdoor_bme280", "temperature")) if r]
    top = max(temperatures + [COMFORT_TEMPERATURE[1]]) * 1.2
    bottom = min(temperatures + [0.0]) * 1.3
    figure.update_yaxes(range=[bottom, top], row=1, col=1)
    return figure


def comfort_figure(long: pd.DataFrame) -> go.Figure:
    """Indoor temperature against humidity: is the room inside the green box?"""
    figure = base_figure("Comfort map", "Humidity (%)", "comfort", height=360)
    figure.update_layout(hovermode="closest")
    x_title(figure, "Temperature (°C)")
    table = sensor_table(long, "indoor_sht45")
    if not {"temperature", "humidity"} <= set(table.columns):
        return empty_message(figure)
    pairs = table[["temperature", "humidity"]].dropna()
    if pairs.empty:
        return empty_message(figure)
    (t_low, t_high), (h_low, h_high) = COMFORT_TEMPERATURE, COMFORT_HUMIDITY
    figure.add_shape(type="rect", x0=t_low, x1=t_high, y0=h_low, y1=h_high, layer="below",
                     fillcolor=COMFORT_FILL, opacity=0.6, line={"width": 0})
    figure.add_annotation(text="Comfort", x=(t_low + t_high) / 2, y=(h_low + h_high) / 2,
                          showarrow=False, font={"size": 13, "color": "#0d5a3d"})
    stamps = [f"{t:%H:%M} UTC" for t in pairs.index]
    figure.add_trace(go.Scatter(
        x=pairs["temperature"], y=pairs["humidity"], mode="markers", customdata=stamps,
        marker={"size": 6, "color": "#9dc8f7"},
        hovertemplate="%{customdata}<br>%{x:.1f} °C · %{y:.0f} %<extra></extra>"))
    last = pairs.iloc[-1]
    figure.add_trace(go.Scatter(
        x=[last["temperature"]], y=[last["humidity"]], mode="markers+text", text=["Now"],
        textposition="top left", cliponaxis=False, textfont={"color": INK, "size": 13},
        marker={"size": 14, "color": INK, "line": {"color": "#ffffff", "width": 3}},
        hovertemplate=f"Now · {stamps[-1]}<br>%{{x:.1f}} °C · %{{y:.0f}} %<extra></extra>"))
    figure.update_xaxes(showgrid=True, gridcolor=GRID,
                        range=[min(t_low - 1, pairs["temperature"].min() - 0.5),
                               max(t_high + 1, pairs["temperature"].max() + 0.5)])
    figure.update_yaxes(range=[min(h_low - 5, pairs["humidity"].min() - 2),
                               max(h_high + 5, pairs["humidity"].max() + 2)])
    return figure


def rgba(colour: str, alpha: float) -> str:
    red, green, blue = (int(colour[i:i + 2], 16) for i in (1, 3, 5))
    return f"rgba({red}, {green}, {blue}, {alpha})"


def trend_figure(result: dict) -> go.Figure:
    """Readings (light), their moving average (strong) and the linear trend (dashed)."""
    unit = DISPLAY_UNITS[result["unit"]]
    figure = base_figure(result["label"], unit, f"trend-{result['key']}", height=420)
    if not result["values"]:
        return empty_message(figure)
    colour = COLOURS[result["key"].split("|")[0]]
    digits = 0 if result["unit"] in ("ppm", "%") else 2
    figure.update_layout(showlegend=True, margin={"t": 88},
                         legend={"orientation": "h", "y": 1.02, "yanchor": "bottom", "x": 0,
                                 "font": {"color": INK}})
    figure.add_trace(go.Scatter(
        x=result["times"], y=result["values"], name="Readings", mode="lines",
        line={"color": rgba(colour, 0.35), "width": 1.5},
        hovertemplate=f"%{{y:.{digits}f}} {unit}<extra>Reading</extra>"))
    figure.add_trace(go.Scatter(
        x=result["times"], y=result["average"],
        name=f"Moving average · {result['samples']} readings", mode="lines",
        line={"color": colour, "width": 3},
        hovertemplate=f"%{{y:.{digits}f}} {unit}<extra>Average</extra>"))
    if result["fitted"]:
        figure.add_trace(go.Scatter(
            x=result["times"], y=result["fitted"], name="Linear trend", mode="lines",
            line={"color": INK, "width": 2, "dash": "dash"},
            hovertemplate=f"%{{y:.{digits}f}} {unit}<extra>Trend</extra>"))
    return figure
