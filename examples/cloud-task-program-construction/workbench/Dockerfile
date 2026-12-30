# The curator tries its tests in its own sandbox. So this image has what the image of a task's tests has, and the emulator.
FROM floci/floci:2.2.0 AS floci
FROM python:3.12-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends build-essential git curl libssl3 iproute2 procps && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir --break-system-packages boto3==1.35.99 pytest==8.3.4 pytest-timeout==2.3.1
RUN groupadd -g 2000 candidate && useradd -u 2000 -g 2000 -m candidate
COPY --from=floci /app/application /opt/floci/floci
