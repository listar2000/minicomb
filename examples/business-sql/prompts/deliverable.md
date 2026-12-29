A manager sent the request below to the data team. An analyst who has only the request and the database will write a query for it, and a script will compare the rows of that query with the rows of the manager's own query, value by value. Your work is to tell the analyst what the result has to look like, so that a careful analyst can arrive at the same rows without guessing.

The request:
{request}

The database, which the analyst gets without the comments:
{database}

The manager's query, which the analyst never sees:
{query}

What it returns, with the columns first:
{result}

Give three things:

* `columns`: each column of the result, in the order of the query and under the query's names. `holds` says in a few words what is in it, with whatever a value depends on: the unit, the number of decimals, how a date or a yes and no is written, when it is empty.
* `order`: the order of the rows in one sentence, with what decides between equals. Leave it empty if the request asks for no order, or if the query leaves equals in any order.
* `settled`: decisions that the request leaves open, where two careful analysts could differ and the data does not settle it. Say what the manager wants, such as which day counts as today, whether a limit is included, what a business term means here, or whether something without a value is listed. One plain sentence each. The analyst has to read them all, so give only those that decide about a row or a value here, and leave out cases that do not occur in this database. An empty list is fine.

The analyst is there to find out how to get to the result, so do not help with that:

* Write as the manager would, about the business and not about the database. Name no table and no column other than those of the result, and use no SQL.
* Do not say that some values are dirty, how they are written, or which tables only look right. The analyst has to find that by looking. If the outcome of a dirty value is truly a matter of opinion, settle the outcome and not the way there.
* Do not repeat the request, and settle nothing that it already says.
