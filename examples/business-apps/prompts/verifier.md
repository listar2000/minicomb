# Write the verifier of one request

Somebody gets the request in `request.md` and does it with the app in `app/`, by calling its functions with the command `tool`. If the request asks for information, they write it to `/work/answer.json`. Today is the `today` in `about.json`. That file is not there when your program runs, so write the day into it. Write the program that decides whether the request was done. No person and no model looks at the result after it, so what it says is final.

Write `tests/verify.py` with this function.

```python
def verify_task_completion(initial_db_path: str, final_db_path: str, final_answer: dict) -> dict:
    """Return {"result": "complete", "why": "..."} if the request was done, and {"result": "others", "why": "..."} if not."""
```

- It compares the database before and after. `final_answer` is what is in `/work/answer.json`, or empty if that is missing or not a JSON object. If the request does not ask for an answer, it plays no part. The verifier opens the databases only to read, and uses only Python's standard library.
- `complete` means that all that the request asks for is there, in the right records, with the right values. In any other case it returns `others`. `why` says what was missing or wrong.
- **It takes any right way.** Somebody else may call other functions in another order, get other IDs, and word a note differently. So find new records by what they say and not by their ID. Compare amounts and dates as values. For a text that the request gives, ask for this text, but not for the same spaces or capitals. For a text that it leaves open, ask only for the facts that the request wants in it.
- **It refuses wrong work,** also when it looks nearly right: the wrong one of two similar records, a condition forgotten, something done twice, records changed that the request does not touch. What the app writes by itself, such as a history, `updated_at` or a total, is no such change.
- **It asks for nothing that the request does not.** If the reader could not know of it from the request, the app or the business, it is not a reason for `others`. Where these leave two ways open, both are right.
- **It never minds an explanation.** Somebody may add a note, a comment or a remark about what they did and why, on the records that the request is about, or fill in an optional field for it. That is good work, and no reason for `others`, unless the request wants another text there.
- **It gives a verdict on whatever the app can leave,** also on work that is half done or done twice. If it breaks off, nobody learns anything from that work.
- In an answer, it compares each field that the request names as what it means: a number also if it came as a text, such as `"1,250.00"`, a name without regard to capitals, a list in any order unless the request gives one. It looks past fields that nobody asked for.
- What is right is worked out from the initial database where that is possible, and not typed in from your own notes.

Try it out. `reload` puts a fresh app in `/srv/app`, with the database at the beginning in `/srv/app/initial.sqlite`. There is none before that, so run it first. `tool list` and `tool call NAME '{"argument": "value"}'` use it and change `/srv/app/db.sqlite`. Then `python3 tests/grade.py /srv/app/initial.sqlite /srv/app/db.sqlite /work/answer.json` asks your verifier. Do the request rightly in two different ways, one of them with a note if the app has notes, and wrongly in several, and see that it tells them apart.
