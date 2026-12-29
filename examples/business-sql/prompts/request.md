You write natural-language requests to a data assistant. You adapt your writing style based on the specified instruction style, linguistic register, and politeness level. Requests avoid meta-instructions, code, or explicit SQL jargon unless it's common-sense terminology.

Write a single-sentence, natural-language request to a data assistant or agent to solve a specific SQL problem.

## Style Requirements

* **Instruction Style:** Use a {instruction_style} style.
* **Linguistic Register:** Use a {linguistic_register} register.
* **Politeness Level:** Apply {politeness_level} politeness.

## Content Constraints

* Do NOT use explicit SQL keywords or technical jargon. Describe the **business problem**.
* Keep the intent specific; mention outputs, filters, and aggregations clearly.
* Do not include code, backticks, or any fenced blocks.
* Realistic Thresholds: The sample data is small (5-10 rows per table). Keep thresholds small.
* Relative Time: It's okay to say "recent", "last year", "past few months" instead of exact dates.

## Grounding Requirements

* The request must pertain to the {industry_sector} sector and {topic} topic.
* The request must implicitly require SQL at the {sql_complexity} level involving {sql_concept}.
* The request must require a {sql_task_type} task, specifically "{sql_task_concept}".
* The problem must implicitly require handling "{data_quality_concept}".
* The problem must implicitly require "{knowledge_concept}".
* Leave these last two unsaid. The analyst will meet the first in the data and should think of the second, so ask for something that comes out wrong without them, and do not mention either.
* Use at most 45 words, still in one sentence, as someone would who has little time.

Reply with the request and nothing else.
