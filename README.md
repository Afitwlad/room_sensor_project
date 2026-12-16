To run : docker compose up --build 
(its normal if its long the first time)
### Virtual Sensors Module
Run the standalone real-time sensor & physics stream (SHT45, SCD41, BME280, DS18B20):
```bash
python -m sensors.virtual_nodes
```

### Plotly + Dash dashboard
A read-only dashboard for the four virtual sensors, in six tabs:
**Overview** (alerts, latest values, indoor vs outdoor), **Indoor** (temperature,
humidity, comfort map), **Air quality** (CO2 bands, ventilation advisor, CO2 histogram),
**Outdoor** (min/max and the 3-hour pressure tendency), **Sensors** (sampling, lost
readings) and **Trends** (moving average and linear trend of any series, with the team's
`trend_analysis` functions). The clock shows the time of the newest reading.
The Streamlit page (collector snapshots) is unchanged.

```bash
pip install -r requirements-dashboard.txt
python -m sensors.virtual_nodes     # terminal 1: writes data/live_stream.jsonl
python dash_app.py                  # terminal 2: open http://127.0.0.1:8050
```

Without a running stream, choose **Demo** (`data/virtual_demo.jsonl`, 8 h
recorded once from `sensors/virtual_nodes.py`). With Docker, open http://localhost/dash/.
Code: `visualization/data.py` (read and prepare), `figures.py` (Plotly), `layout.py` (Dash).
Checks: `python -m unittest discover -s checks -p "test_dash_dashboard.py" -v`
