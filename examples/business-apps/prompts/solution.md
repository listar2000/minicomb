# Do one request, rightly and nearly rightly

`request.md` is a request to somebody who operates the app in `app/`. They call its functions with the command `tool`: `tool list` prints them, and `tool call NAME '{"argument": "value"}'` calls one. Today is the `today` in `about.json`.

Write two bash scripts.

1. `solution/solve.sh` does the request, completely and as its reader would understand it. It uses only `tool`, besides ordinary commands such as `jq` and `python3` to read what `tool` printed, and it writes `/work/answer.json` if the request asks for an answer. What `request.md` does not say, such as an ID, the script gets from an earlier call.
2. `near-miss.sh` is the same work by somebody in a hurry. It gets nearly everything right, but it makes one mistake that is easy to make here and that matters to whoever asked: the wrong one of two similar records, a condition overlooked, an exception forgotten, a wrong sum. What it leaves behind is clearly not what `request.md` asks for.

Both run to their end without an error, in a place where only `tool` reaches the app, so they cannot read its code or its database. A list shows 50 records at a time.

Try them out. `reload` puts a fresh app in `/srv/app`, with the database as at the beginning. There is none before that, so run it first and then before each try, and look at what a script left with `sqlite3 /srv/app/db.sqlite`.
