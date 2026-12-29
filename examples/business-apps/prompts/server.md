# Write the app

Write `app/server.py`: one Python file, an MCP server with the functions in `interface.json` as its tools, over the database in `app/schema.sql` and `app/data.sql`. Leave the other files as they are.

It uses Python 3.12, its standard library and the package `mcp` 1.30, and starts like this:

```python
import sqlite3
from pathlib import Path

from mcp.server.fastmcp import FastMCP

DATABASE = Path(__file__).with_name("db.sqlite")
mcp = FastMCP("the app's name")


@mcp.tool()
def get_something(something_id: int) -> dict:
    """What it does, as interface.json says."""


if __name__ == "__main__":
    mcp.run()
```

- Each function in `interface.json` is a tool with the same name, arguments and description, and does all that it promises. Use exact types: `Literal` for a few allowed values, `X | None = None` for what may be left out. Say what an argument means with `Annotated[..., Field(description=...)]`.
- Every call is a process of its own, so all that has to last is in the database. A call that changes several tables changes all of them or none.
- It behaves as the business does. What goes with a change in a real app happens too: a history gets its entry, a total is right again, a status that cannot follow another is refused.
- It refuses what it cannot do with a `ValueError` whose message says what was wrong and what would work: a record that is not there, a value out of range, a text that is not a date. It never answers with a stack trace, and never does half of it in silence.
- Results are plain dictionaries and lists. A search that finds nothing returns an empty list. A list has 50 records at most, and says how many there are in all.
- It never reads the clock. Today is always the `today` of `day-and-names.json`, also in what the app writes into the database.
- Nothing in it speaks of a particular request.

Try it out. `reload` builds the app afresh in `/srv/app`, with the database as at the beginning, so run it after each change. Then `tool list` prints the tools, and `tool call NAME '{"argument": "value"}'` calls one. Call every tool with good and with bad arguments. Then do each request in `requests.json` from beginning to end with `tool` alone, look at what it left in `/srv/app/db.sqlite`, and `reload` before the next.
