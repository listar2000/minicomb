Revise a task for a data analyst. The analyst gets a manager's request, a SQLite database without the comments and the result description in `deliverable.json`. We compare the rows of the analyst's query with those of `query.sql` on this database and on a second copy with different rows.

Start with `/reading/trials/summary.md`. Read the queries the analysts tried. What let them through, or where did they get stuck?

$reminder

Difficulty can come from more business rules to combine, traps in the data or more steps in the query. For example, put sales on both sides of a cutoff that the analyst has to work out. Never hide a fact the analyst needs. Each inference must follow from the data or from knowledge of the business. Put company-specific facts in a core table.

Keep these settings of the blueprint.

* $industry_sector, $topic. The request's style is $instruction_style, its register $linguistic_register and its politeness level $politeness_level.
* $sql_complexity SQL using $sql_concept. The task is $sql_task_type, specifically $sql_task_concept.
* The analyst must notice $data_quality_challenge ($data_quality_concept) and apply $knowledge_dependency ($knowledge_concept). Leave both unsaid in the request.

Carry each change through all three files. We will write the result description and second copy again.

* `request.txt` stays one natural sentence of at most 45 words. Keep the desired result, filters and calculations at least as clear. Leave out SQL, the solution and the judge's reasons.
* `database.sql` keeps its four headers and no other comments. Use only CREATE TABLE and INSERT, with snake_case names, primary and foreign keys and literal dates. Email addresses end in example.com, example.org or .example. Keep 3–5 linked core tables and 1–2 distractors linked to them. One distractor should look useful until its name or rows give it away. Give each table 3–5 extra columns and 5–10 realistic rows. Mix clean and dirty values in TEXT columns.
* `query.sql` is one uncommented SELECT or WITH statement for SQLite 3.46. Clean the data, ignore distractors, name each result column and settle ties. Anchor relative dates in the data. Keep the work proportional to the rows.

Before you finish, run the query on the revised database with Python's `sqlite3` and check the rows against the request.
