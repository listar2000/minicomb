# Fill the app's database

`app/schema.sql` is the database of the app that `scenario.json` describes. Write its records to `app/data.sql`, with an `INSERT` statement for each record that names its columns. No table stays empty. You may write a script that prints these statements, in `/tmp`. Leave the other files as they are.

Go through the requests in `requests.json` one by one. For each, work out what has to be there already so that it can be done from the start, and add it. Then add what makes it real work: records that fit all but one of the conditions, older versions, closed and cancelled ones.

What a request asks for still has exactly one right answer, and the request does not say everything. So go through it as somebody who knows this business well, and look at each record that they might treat differently from you. Either the app's records settle it, such as a contract's terms, or a note from an earlier case, or how the company always did it, or you change the record until the question does not come up. Nothing is there to mislead: a record must not make a true expert give another answer than yours.

- The user with the ID 1 comes first, and is the one who is signed in. Most of what belongs to somebody belongs to this user or their team.
- It looks like a company that has been working for a while. A list in the app shows 50 records at a time, and the tables that people search most have several times as many. The others have as many as such a company would. They spread over the months before and after `today`, in every status, with small and large amounts. Totals, dates and statuses agree with each other across tables.
- What the requests need does not stand out. Similar names, near misses and old versions are just as common where no request looks, and not every limit has a record exactly on it.
- Dates are written out as `YYYY-MM-DD` or `YYYY-MM-DD HH:MM:SS`. Do not use SQLite's clock.
- `day-and-names.json` has `today`, and the names for people: a first name with a surname, in any combination. Companies are invented. No real brands.
- No note, name or description gives away that a record is there for a request.

`reload` builds the app in `app/` afresh in `/srv/app`, and prints which statements failed and how many records each table has. After it, `sqlite3 /srv/app/db.sqlite` lets you look at the result. Before you stop, check with queries that each request can be done and has one right outcome.
