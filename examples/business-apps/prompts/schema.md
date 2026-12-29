# Design the app's database

`scenario.json` describes a business application, and `requests.json` has what its users will ask for. Write the SQLite schema of a small copy of this app to `app/schema.sql`: SQL statements one after the other, and no records.

- It has the tables and columns that the requests need, with what surrounds them in a real app of this kind, and nothing that no request comes near.
- Primary keys, foreign keys, indexes, `NOT NULL` and `CHECK` constraints say what the business says: which statuses exist, that an amount is not negative, that a number is used once. A short comment says what a name does not: a unit, how days are counted, what a rate applies to.
- Tables that something happens to have `created_at` and `updated_at` where that is usual.
- The user is signed in already and has the ID 1. A table of users has names, roles and contact details, and no passwords, tokens or sessions.
- Nothing in it speaks of a particular request, and no column holds what a request asks the reader to find out or calculate.

`reload` builds the app in `app/` afresh in `/srv/app`, and prints which statements failed.
