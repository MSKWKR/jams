FROM python:3.15.3-alpine3.25@sha256:13776e2caf0d34b5e76aedb7cec8682d4912b694e2cfda15ec7391124c1d211b
RUN apk upgrade --no-cache && python -m pip uninstall -y pip && rm -rf /usr/local/lib/python*/ensurepip
WORKDIR /app
COPY server/jams/sources.py ./jams/sources.py
COPY crawler/worker.py ./worker.py
COPY crawler/proxy.py ./proxy.py
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 JAMS_STAGING_DIR=/staging
USER 10001:10001
CMD ["python", "worker.py"]
