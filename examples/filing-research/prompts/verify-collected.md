Verify whether another chunk contains the same facts as a chunk that supports a clue.

We have a question with clues that lead to an answer, the truth. A chunk of an SEC filing was found to support one of the clues. Now look at another chunk, and copy out the words that say the same:

- `chunk_quotes`: the words of the additional chunk that contain the same facts as the key words of the original.
- `clue_quotes`: the words of the clue that these support.
- `truth_quotes`: $truth_rule
- `reasoning`: how the additional chunk relates to the original and to the clue, or why it is not relevant.

Each quote is an exact excerpt, which a program looks for in the text. Keep it short.

If the additional chunk contains only some of the facts, it is still valid, as long as it helps to answer the question. If it contains nothing relevant, leave `clue_quotes` and `chunk_quotes` empty.

<question>
$question
</question>

<truth>
$truth
</truth>

<clue>
$clue_quotes
</clue>

<key_words_of_the_original>
$chunk_quotes
</key_words_of_the_original>

<additional_chunk id="$chunk_id">
$chunk
</additional_chunk>
