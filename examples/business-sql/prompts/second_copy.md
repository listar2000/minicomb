The request, the database and the query below make a task for data analysts, who write a query of their own. A script runs their query and compares its rows with those of the right query. With so few rows, a wrong query can return the right rows by luck, so it is also run on a second copy of the database, which the analysts never see. Write the rows of that second copy.

The request:
{request}

What the analysts are told about the result:
{deliverable}

The first copy of the database:
{database}

The right query:
{query}

Give two things.

`inserts`: the INSERT statements for all tables of the second copy, without CREATE TABLE and without comments.

* 5-10 rows in each table, with other people, amounts and dates than in the first copy. A foreign key leads to a row that exists, unless some in the same column lead nowhere in the first copy too.
* The analysts can only prepare for what they see in the first copy. So each odd way of writing a value has to occur in the first copy too, in the same column, and the right query has to read it correctly. Bring in no new format, spelling or code, no new kind of gap, and no odd case that neither the first copy nor the request shows.
* Every rule in the request, and every decision that the analysts are told about, makes a difference to the result: there is a row just inside and a row just outside of each limit, and there are odd values in rows that count.
* The right query returns several rows, unless the request asks for one, and they differ from those of the first copy. No two rows tie where the order or a limit would then be a matter of luck.
* No NOW() or CURRENT_DATE.

`wrong_queries`: three queries that a hasty analyst could write, each with one `mistake` that you name in a few words. Each returns the same columns as the right query and runs without an error, but the mistake shows in its rows, on one of the two copies.

* The first takes the odd values as they stand.
* The second misses what the request only implies: {knowledge_concept}.
* The third is a mistake of your choice that a good analyst could really make here.

A query that reads the request in another defensible way is not wrong, so do not list one.
