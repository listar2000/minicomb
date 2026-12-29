The request, the database and the query below make a task for data analysts, who write a query of their own. A script runs their query and compares its rows with those of the right query. With so few rows, a wrong query can return the right rows by luck, so it is also run on a second copy of the database, which the analysts never see. Write that second copy so that it finds out each mistake that a hasty analyst could make.

The request:
{request}

What the analysts are told about the result:
{deliverable}

The first copy of the database:
{database}

The right query:
{query}

Give two things.

`wrong_queries`: three to six queries, each of which misses one rule of the right query and is right otherwise. Each has a `mistake` that names the rule in a few words, returns the same columns, and runs without an error. Go through the right query and what the analysts are told, and take the rules that are easiest to miss:

* The first query takes the odd values as they stand: {data_quality_concept}.
* The second misses what the request only implies: {knowledge_concept}.
* Then each decision under `settled`, and what the request says in passing: that a chain goes on at any depth (the wrong query stops after two levels), what decides between equals (it leaves that out), how many rows are wanted, or that one person can have several rows (it keeps one).

Do not list a mistake that contradicts the plain words of the request, because nobody makes it. A query that reads the request in another defensible way is not wrong, so do not list one either.

`inserts`: the INSERT statements for all tables of the second copy, without CREATE TABLE and without comments.

* 15-30 rows in the tables whose rows the right query counts, adds up or lists, and 5-10 in the others, with other people, amounts and dates than in the first copy. A foreign key leads to a row that exists, unless some in the same column lead nowhere in the first copy too.
* Each of the wrong queries returns wrong rows on this copy. So a chain goes deeper than two levels, rows that tie stand here in another order than in the right result, more rows qualify than a limit lets through, and there is a row just inside and a row just outside of each boundary.
* The analysts can only prepare for what they see in the first copy. So each odd way of writing a value has to occur in the first copy too, in the same column, and the right query has to read it correctly. Bring in no new format, spelling or code, no new kind of gap, and no odd case that neither the first copy nor the request shows.
* Where two careful analysts could still differ, because neither the request nor what they are told decides it, no row may depend on it.
* The right query returns several rows, unless the request asks for one, and they differ from those of the first copy. Where it has no rule for equals, nothing ties.
* No NOW() or CURRENT_DATE. E-mail addresses end in example.com, example.org or .example.
