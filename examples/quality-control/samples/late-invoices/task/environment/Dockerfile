FROM python:3.12-slim-bookworm
WORKDIR /app
COPY ledger.sql /tmp/ledger.sql
RUN python3 -c "import sqlite3; sqlite3.connect('/app/ledger.db').executescript(open('/tmp/ledger.sql').read())" && rm /tmp/ledger.sql
