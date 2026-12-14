# Streamlit dashboard image (needs Python 3.11+)
FROM python:3.12-slim
WORKDIR /app
COPY requirements-dashboard.txt .
RUN pip install --no-cache-dir -r requirements-dashboard.txt
COPY . .
EXPOSE 8501
CMD ["python", "-m", "streamlit", "run", "dashboard.py", \
     "--server.address=0.0.0.0", "--server.port=8501", "--server.headless=true"]
