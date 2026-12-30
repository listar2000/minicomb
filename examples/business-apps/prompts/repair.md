# Find out who is wrong

This folder holds a task: a request (`request.md`) to somebody who operates the app in `app/` with the command `tool`, a verifier (`tests/verify.py`) that decides whether the request was done, and a solution (`solution/solve.sh`). The solution was written by somebody who had not seen the verifier. `near-miss.sh` has a mistake in it on purpose. The verifier has to accept the solution, and refuse the near miss and no work at all. It does not, as the problems below say.

Find out why, and correct the file that is wrong:

- **the verifier,** if it asks for something that the request does not say, does not take a right way, or overlooks a mistake;
- **the solution,** if it does not do what the request says;
- **the near miss,** if what it does is right after all, or if it breaks off. It runs to its end and makes one mistake that is easy to make and that matters;
- **the request,** if two careful people could understand it differently. Then change as few words as you can. It still sounds like a colleague, and it never explains how it will be checked.

Do not make the verifier accept something only because the solution does it. `task/` is put together from the other files after you. You have one try.

To try things out: `reload` puts a fresh app in `/srv/app`, with the database at the beginning in `/srv/app/initial.sqlite`. There is none before that, so run it first. `tool list` and `tool call NAME '{"argument": "value"}'` use it and change `/srv/app/db.sqlite`. `python3 tests/grade.py /srv/app/initial.sqlite /srv/app/db.sqlite /work/answer.json` asks the verifier.
