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

### Calibration of the virtual sensors
The Dash dashboard always shows calibrated **Live** readings: it calibrates the live
stream as it reads it. The **Demo** recording is shown as it was recorded. Sensors in the same zone are compared at the same
timestamps of the current run: the SCD41 against the SHT45 indoors and the BME280
against the DS18B20 outdoors. Readings that disagree far more than usual are dropped,
and the correction is the median difference (`reference = sensor + offset`); it removes
the BME280's +0.25 °C bias. The **Sensors** tab lists each correction with the latest
raw and calibrated value; a sensor waits until it has 10 matching readings. The stream file itself is never changed, and the
correction uses the team's `calibration.calibrate_value`.

```bash
python sensor_calibration.py        # fit once on data/live_stream.jsonl -> output/calibration/
python calibration_report.py        # check against the simulated truth -> output/calibration/
```

`calibration_report.py` simulates 48 h, fits on the first 24 h and measures on the last
24 h how far each sensor is from the true value: the BME280's error (RMSE) drops by
about 40 %; the SCD41 already agreed with the SHT45, so it barely changes.
Checks: `python -m unittest discover -s checks -p "test_sensor_calibration.py" -v`
