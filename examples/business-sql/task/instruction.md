{request}

The data is in the SQLite database `/app/company.db`. Look around in it before you start, for example with `sqlite3 /app/company.db`.

Write one SQL query to `/app/query.sql` that answers the request. It returns these columns, in this order:

{columns}

{order}
{settled}
The query will be used again when the data has changed. So it has to give the right rows for the database as it is, and also for another copy that has the same tables and other rows, with values written in the same ways. It has to be a single statement that starts with `SELECT` or `WITH` and runs in SQLite 3.46. Numbers may differ from the right ones by 0.01.
