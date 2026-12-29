A manager sent the request below to the data team. An analyst who has only the request and the database will write a query for it, and a script will compare the rows of that query with the rows of the manager's own query, value by value. The query will be used again on other rows of the same kind. Your work is to tell the analyst what the result has to look like, so that a careful analyst can arrive at the same rows without guessing.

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
* `settled`: decisions that the request leaves open, where two careful analysts could differ and neither the data nor common sense settles it. Say what the manager wants, such as from which day "recent" counts back, whether a limit is included, what a business term means here, or whether something closed or without a value counts. One plain sentence each. The analyst has to read them all, so give the few in which another choice would change the rows, here or with other rows of the same kind, and none for something that this data never shows, such as two spellings that differ only in capitals. An empty list is fine.

The analyst is there to find out how to get to the result, so do not help with that:

* Write as the manager would, about the business and not about the database. Name no table and no column other than those of the result, and use no SQL.
* The analyst has to notice this in the data: {data_quality_concept}. So do not say that some values are dirty, how they are written, or which tables only look right. If the outcome of a dirty value is truly a matter of opinion, settle the outcome and not the way there.
* The analyst has to work this out: {knowledge_concept}. So do not settle it. But where it makes a word of the request mean something else than a careful analyst would take it for, say whose meaning counts and leave the rest to be looked up in the database: "last year as our budgets count it", "regions as the board gets them reported". Half an explanation is worse than none, because it sounds as if nothing else were open. The one exception is a fact that neither the data nor knowledge of the business can tell. Then give the fact, and not what follows from it.
* Give a rule and never its outcome for these rows: "counted back from the latest order on record", not a date or a year.
* Do not repeat the request, and settle nothing that it already says.
