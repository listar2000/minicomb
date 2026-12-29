# Write {count} requests to the people who operate an app

`scenario.json` describes a business application. `day-and-names.json` has the working day on which all of your requests are made, `today`, and names for people. We will build a small working copy of it: a database, and functions that a program can call. Write what its users want done. The database, the functions and the tests will be made only for these requests, so your requests decide what the app becomes.

Write `requests.json`, with exactly {count} requests:

```json
{
  "app": "the app's name, as the description gives it",
  "requests": [
    { "name": "a-few-words-in-kebab-case", "text": "..." },
    { "name": "one-that-asks-for-information", "text": "...", "report": { "field_name": "what it is, its type, how it is rounded or sorted" } }
  ]
}
```

Only a request that asks for information has a `report`: the reader fills in these fields, so that the answer can be checked without understanding prose. Say in `text` what is wanted, and in `report` in which form. A field says what it is, and never how to work it out.

Each request

- **is something a business needs,** put the way one colleague asks another who operates the app. It names the goal and the rule, and leaves the steps to the reader. One to three sentences, as short as a busy person writes them, and in the words that people use: "waiting for documents", not `documentation_pending`.
- **is complete.** The reader cannot ask back, so it has the names, amounts, dates and texts that only the person who asks can know. It gives a number, such as that of an invoice, where a real person would have it in front of them, and otherwise what they would remember. What the app already holds is not repeated: the reader looks it up.
- **has one right outcome.** Two careful people who know the business would do the same. But the request does not do their thinking for them. What the business or the app's records settle, it leaves out. It names no exception, no borderline case and no rule for a tie that the records will turn out to hold, because whoever asks does not know of them. It only says what nobody but them can decide.
- **can be done with functions alone, and one can see that it was done.** Nothing is clicked, opened, uploaded or downloaded. Each thing that it asks for leaves a trace in the app's records, or is a field of the report.
- **starts after the login.** The user is signed in. Nothing about accounts, passwords or signing in.
- **stands alone.** Each is made on a fresh copy of the same database. What it speaks of is there already, unless it asks to create it, and it never relies on another request.
- **does not depend on the clock.** Dates are given, or relative to `today`.
- **takes its people from the names given,** a first name with a surname, in any combination. Companies, products and places of business are invented. No real brands.

Make them as different as the work in such a company is: different parts of the app, common and rare, creating, changing, cancelling, correcting, looking up, summing up. Let the effort vary too: about a third take one to three calls, a third four to six, and a third seven or more. A request is not harder because it lists more values to type in. It is harder when the reader has to find the right record from what a colleague would know about it (a name, a city, last month's letter), compare several, apply a rule with a condition or an exception, or calculate. Two or three requests only ask for information, and the others change something.
