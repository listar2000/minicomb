# Where the agents and the checks work: the software of a finished task, and SQLite's command line.
FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl git jq sqlite3 && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir mcp==1.30.0
# `reload` starts the app in app/ afresh, and `tool` is the command of a finished task.
RUN mkdir /work \
 && printf '#!/bin/sh\nrm -rf /srv/app /work/* && cp -r /workspace/app /srv/app && exec python3 /srv/app/build.py\n' > /usr/local/bin/reload \
 && printf '#!/bin/sh\nexec python3 -I /srv/app/tool.py "$@"\n' > /usr/local/bin/tool \
 && chmod 755 /usr/local/bin/reload /usr/local/bin/tool
