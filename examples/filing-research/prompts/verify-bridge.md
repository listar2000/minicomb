Extract the evidence for a connection between two companies in a search task with several steps.

The first part of the task leads to an answer about one company. The bridge connects this answer to a fact about another company. You get the first part, the chunk that states its answer, the clue for the bridge, and the chunk of an SEC filing of the other company that is said to establish the connection. Copy out:

- `chunk_quotes`: the words of the chunk that connect to the earlier answer.
- `clue_quotes`: the words of the bridge's clue that these support.
- `truth_quotes`: leave this list empty.
- `contradicts`: the words of the chunk that show that the bridge's clue is wrong, or was no longer right at some time in 2025 although the clue says so without a limit in time. A clue that says as of when it holds, such as "at the end of the year" or "in its annual report", is not contradicted by what changed later. Neither is it by a chunk that is only about something else. Leave the list empty if there is nothing, which is the usual case.
- `reasoning`: how the chunk connects the earlier answer to the other company, or why it does not.

Each quote is an exact excerpt, which a program looks for in the text. Keep it short, from a few words to a sentence.

**If the chunk does not really connect to the earlier answer in the way the clue says, leave `clue_quotes` and `chunk_quotes` empty.**

<first_part>
$earlier
</first_part>

<chunk_that_states_the_answer>
$truth_chunk
</chunk_that_states_the_answer>

<clue_for_the_bridge>
$clue
</clue_for_the_bridge>

<why_it_was_chosen>
$reasoning
</why_it_was_chosen>

<chunk id="$chunk_id">
$chunk
</chunk>
