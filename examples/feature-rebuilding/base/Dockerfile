# The one image that every task starts from. The agents that build the tasks work in it too.
FROM node:22-trixie
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      cmake golang jq ninja-build python3-pip python3-pytest python3-venv ripgrep sqlite3 \
 && rm -rf /var/lib/apt/lists/*
ENV PIP_BREAK_SYSTEM_PACKAGES=1 GOTOOLCHAIN=local
WORKDIR /app
