FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl jq sudo && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir mcp==1.30.0
# The solver is `agent` and works in /work. The app belongs to `app`, so its code and its database can only be reached
# through the command `tool`, which sudo lets `agent` run as `app`. All that `tool` says is on its standard output. On the
# other one, sudo complains at each call where a sandbox cannot look up its own name. The rule for sudo wants an argument,
# so without one `tool` asks for `help`, and `tool.py` prints how it is used.
RUN useradd --create-home --shell /bin/bash agent && useradd --system --shell /usr/sbin/nologin app && install -d -o agent /work
COPY app/ /srv/app/
RUN python3 /srv/app/build.py && chown -R app: /srv/app && chmod -R go-rwx /srv/app \
 && printf '#!/bin/sh\nexec sudo -n -u app /usr/local/bin/python3 -I /srv/app/tool.py "${@:-help}" 2>/dev/null\n' > /usr/local/bin/tool \
 && chmod 755 /usr/local/bin/tool \
 && echo 'agent ALL=(app) NOPASSWD: /usr/local/bin/python3 -I /srv/app/tool.py *' > /etc/sudoers.d/tool \
 && chmod 440 /etc/sudoers.d/tool
WORKDIR /work
