Verify whether another chunk contains the same facts as a chunk that supports a clue.

We have a question with clues that lead to an answer, the truth. A chunk of an SEC filing was found to support one of the clues. Now look at another chunk, and copy out the words that say the same, or that speak against it:

- `chunk_quotes`: the words of the additional chunk that contain the same facts as the key words of the original.
- `clue_quotes`: the words of the clue that these support.
- `truth_quotes`: $truth_rule
- `contradicts`: the words of the additional chunk that show that the clue is wrong, or was no longer right at some time in 2025 although the clue says so without a limit in time. A clue that says as of when it holds, such as "at the end of the year" or "in its annual report", is not contradicted by what changed later. Neither is it by a chunk that is only about something else. Leave the list empty if there is nothing, which is the usual case.
- `reasoning`: how the additional chunk relates to the original and to the clue, or why it is not relevant.

Each quote is an exact excerpt, which a program looks for in the text. Keep it short.

If the additional chunk contains only some of the facts, it is still valid, as long as it helps to answer the question. If it contains nothing relevant, leave `clue_quotes` and `chunk_quotes` empty.

<question>
$question
</question>

<truth>
$truth
</truth>

<all_clues>
$clues
</all_clues>

<the_clue_that_the_original_supports>
$clue_quotes
</the_clue_that_the_original_supports>

<key_words_of_the_original>
$chunk_quotes
</key_words_of_the_original>

<additional_chunk id="$chunk_id">
$chunk
</additional_chunk>
