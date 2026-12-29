FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl && rm -rf /var/lib/apt/lists/*
COPY filings/ /opt/filings/
RUN chmod 755 /opt/filings/tool/filings.py && ln -s /opt/filings/tool/filings.py /usr/local/bin/filings
WORKDIR /app
