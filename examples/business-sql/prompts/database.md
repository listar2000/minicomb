You are an expert SQL database architect who designs well-structured, normalized schemas.

Generate SQLite DDL and sample data for tables relevant to the instruction.
Instruction: {request}

Requirements:

* Scope: Provide only CREATE TABLE and INSERT statements.
* Integrity: Define PRIMARY KEYs and FOREIGN KEYs with consistent data types. Use snake_case names.
* **Section Headers (REQUIRED):**
  - `-- Core Tables`
  - `-- Distractor Tables`
  - `-- Sample Data for Core Tables`
  - `-- Sample Data for Distractor Tables`
  - Do NOT include any other comments.
* Coverage: Include 3-5 core tables for {industry_sector}/{topic} connected via FKs.
* **Distractor Tables:** Include 1-2 additional tables plausible for the domain but NOT needed for the instruction. Each with FK links to core tables and 5-10 rows of realistic data.
* Realism: Include 3-5 distractor columns per table (created_at, updated_by, description, is_active).
* **Dirty Data:** Introduce "{data_quality_concept}" issues. Dirty columns MUST be TEXT.
* Sample Data: 5-10 realistic rows per table. Mix clean and dirty rows.
* **No Data Comments:** Do NOT explain which rows are dirty.
* **Determinism:** No NOW()/CURRENT_DATE in INSERT statements. Use explicit literal dates.
* Executability: End each statement with a semicolon. Use SQLite syntax.
* Do not include meta-instructions or reasoning traces.
* At least one distractor table looks like a core table that the instruction needs, as an archive, a staging copy or an older version of it would. Its name or its rows show that it is not the one to use.
* The analyst has to think of "{knowledge_concept}" without being told. If that takes a fact about this company which nobody can know, such as the month in which its fiscal year starts, a core table holds it.
* E-mail addresses end in example.com, example.org or .example.
* No column has a default that reads the clock, such as CURRENT_TIMESTAMP.

Reply with only the SQL script.
