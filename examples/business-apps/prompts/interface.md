# Design the app's functions

`app/schema.sql` is the database of the app that `scenario.json` describes. Its users will ask for what is in `requests.json`, and somebody will do that by calling functions. Write the list of these functions to `interface.json`, in the format of `interface.schema.json`. Leave the other files as they are.

- **As few as the requests need, each for one thing.** Prefer small functions that can be combined, such as finding, reading, creating and updating one kind of record. No function does a whole request, or answers a question that only one request asks.
- **Nothing is missing.** Go through the requests part by part. For each thing that somebody is asked to do or to find out, there is a function that does it or shows it.
- **They are the app's, not the requests'.** Somebody with quite another request would find them just as natural. Descriptions and examples use none of the names, numbers or texts in `requests.json`.
- **What a reader has to find out, they can find out:** by searching with the filters that such an app has, and by reading a record with what belongs to it.
- **The signed-in user has the ID 1.** Functions act as this user without being told. There is none for signing in.
- **They speak to somebody who sees nothing else,** and never the schema. The description says what a function does, when to use it and what it changes besides, such as a history or a total. Where the schema has a rule or a comment that an operator has to know, the description or an argument says it too: a unit, how days are counted, what a rate applies to, which status can follow which. Arguments have exact types, and the values allowed if there are only a few.
- **A list shows 50 records at most,** says how many there are in all, and can go on from there.
- `tables` names the tables that a function reads or writes.
