Revise a task for a data analyst. The analyst gets a manager's request, a SQLite database without the comments and the result description in `deliverable.json`. We compare the rows of the analyst's query with those of `query.sql` on this database and on a second copy with different rows.

Start with `/reading/trials/summary.md`. Read the queries the analysts tried. What let them through, or where did they get stuck?

$reminder

If the task is too easy, combine business rules the analyst can infer, put rows on both sides of a cutoff or add query steps that are clear but easy to get wrong. Read `settled` in `deliverable.json`. A rule the manager would have to spell out there only makes the task longer. If the task is too hard, remove a trap or simplify a calculation.

Never hide a fact the analyst needs. Each inference must follow from the data or from knowledge of the business. Put company-specific facts in a core table.

Keep these settings of the blueprint.

* $industry_sector, $topic. The request's style is $instruction_style, its register $linguistic_register and its politeness level $politeness_level.
* $sql_complexity SQL using $sql_concept. The task is $sql_task_type, specifically $sql_task_concept.
* The analyst must notice $data_quality_challenge ($data_quality_concept) and apply $knowledge_dependency ($knowledge_concept). Leave both unsaid in the request. Add no other oddity unless the data or the result description makes clear how to treat it.

You cannot edit `deliverable.json` or `second_copy.json`. The author will rewrite both. Carry each change through the request, database and query.

* `request.txt` stays one natural sentence of at most 45 words. Keep the desired result, filters and calculations at least as clear. Leave out SQL, the solution and the judge's reasons.
* `database.sql` keeps its four headers and no other comments. Use only CREATE TABLE and INSERT, with snake_case names, primary and foreign keys and literal dates. Email addresses end in example.com, example.org or .example. Keep 3–5 linked core tables and 1–2 distractors linked to them. One distractor should look useful until its name or rows give it away. Give each table 3–5 extra columns and 5–10 realistic rows. Mix clean and dirty values in TEXT columns. No constraint may show how to clean a value. Store values the query returns directly in an unambiguous form, such as names without stray spaces.
* `query.sql` is one uncommented SELECT or WITH statement for SQLite 3.46. Clean the data, ignore distractors, name each result column and settle ties. Anchor relative dates in the data. Keep the work proportional to the rows.
* Rewrite `to_find.txt` for the whole revised task. Give the author one line per thing the analyst must work out alone. Say what it is and where to find it in a table or column, or what common knowledge of the business settles it.

Before you finish, run the query on the revised database with Python's `sqlite3` and check the rows against the request.
