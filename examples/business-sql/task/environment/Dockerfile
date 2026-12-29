FROM python:3.12-slim-trixie
RUN apt-get update && apt-get install -y --no-install-recommends sqlite3 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY database.sql /tmp/database.sql
RUN sqlite3 /app/company.db < /tmp/database.sql && rm /tmp/database.sql
