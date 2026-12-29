Extract the evidence for a search task from one chunk of an SEC filing.

You get the clues, the question, its answer (the truth), and one chunk that is said to support a clue. Copy out:

- `chunk_quotes`: the words of the chunk that support a clue.
- `clue_quotes`: the words of the clues that these support.
- `truth_quotes`: the words of the chunk that state the truth, if it does. Otherwise leave the list empty.
- `reasoning`: how the quotes from the chunk support the clue, or why the chunk is not relevant.

Each quote is an exact excerpt, which a program looks for in the text. Keep it short, from a few words to a sentence. When the evidence is in several places, give several quotes.

**If the chunk does not really contain what a clue says, leave `clue_quotes` and `chunk_quotes` empty.** That says that the chunk is not valid evidence.

<clues>
$clues
</clues>

<question>
$question
</question>

<truth>
$truth
</truth>

<why_it_was_chosen>
$reasoning
</why_it_was_chosen>

<chunk id="$chunk_id">
$chunk
</chunk>
