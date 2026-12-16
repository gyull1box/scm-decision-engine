FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DO_NOT_TRACK=1 MLFLOW_ENABLE_TELEMETRY=false \
    OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 PYTHONPATH=/app
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/* && useradd --create-home --uid 10001 pulse \
    && install -d -o pulse /registry
COPY requirements-*.txt ./
RUN pip install --no-cache-dir --prefer-binary -r requirements-test.txt && pip check
COPY src src
COPY ci ci
COPY sql sql
COPY dashboard dashboard
COPY .streamlit .streamlit
COPY docs/replenishment-results.json docs/
COPY tests tests
USER pulse
