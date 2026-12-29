You are an expert SQL programmer who solves problems with clean, efficient, and perfectly structured queries. Return only the final SQL.

Write SQLite SQL for the instruction using only the provided database context.
Instruction: {request}

Database Context:
{database}

Requirements:

* Validity: You are strictly forbidden from referencing any table or column not in the context.
* Handle Data Quality: Correctly handle "{data_quality_concept}" using appropriate cleaning functions.
* Apply Knowledge: Apply "{knowledge_concept}" even if it requires inferring unstated logic.
* Grounding: The SQL must demonstrate {sql_concept} and {sql_task_type}.
* Precision: Avoid SELECT *. Explicitly list columns; alias computed columns descriptively.
* Alignment: Match the {sql_complexity} level.
* **Relative Time Anchoring:** Do NOT use CURRENT_DATE or real-time functions. Anchor to max date in data.
* **No Unasked Joins:** Do NOT join distractor tables or select distractor columns.
* **Logic:** Prefer CTEs to clean/normalize first, then compute/aggregate.
* Comments: Do not include inline comments.
* Formatting: Terminate with semicolons.
* Use SQLite syntax: strftime for dates, LIMIT instead of TOP.
* Do NOT use LATERAL joins or REGEXP_REPLACE. Use REPLACE()/SUBSTR() for cleaning.
* Date Parsing: Normalize with REPLACE(date_col, '/', '-') inside date()/strftime().
* Write one statement, for SQLite 3.46. The rows are a small sample of much larger tables, so the work of the query should grow in step with the rows.
