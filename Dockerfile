
FROM python:3.14.2-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MPLBACKEND=Agg \
    MPLCONFIGDIR=/tmp/matplotlib \
    TSN_LIBRARY_PATH=/opt/hamza

# Install CBS dependencies
COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt

# CBS HTTP service, metadata and execution-stage packages
COPY cbs_service.py oaas.py optimizer_metadata.py routing.py resource_measurement.py ./
COPY pre_optimization/ ./pre_optimization/
COPY optimization/ ./optimization/
COPY post_optimization/ ./post_optimization/

EXPOSE 8001

CMD ["python", "-m", "uvicorn", "cbs_service:app", "--host", "0.0.0.0", "--port", "8001"]