Build a piece of office work that will be used to train and test professionals. description.md is the plan, item.json names the occupation, and text/references/ has the text of the seed, the real document that the work is about. You may improve the plan where it does not hold.

task/ is a task folder for Harbor. The seed is already in `task/environment/files/`. Leave it as it is, and also `task/task.toml`, both Dockerfiles, `solve.sh` and the grader in `task/tests/`. Write these four parts:

1. **The other documents**, one to four, in `task/environment/files/`. Real office files in the format that they would have (.xlsx, .docx, .csv, .pdf, .md), with the names that they would have.
2. **The request**, `task/instruction.md`. A message from the manager to a colleague.
3. **The golden deliverables**, in `task/solution/deliverables/`: what an excellent professional would hand in.
4. **The rubric**, `task/tests/rubric.json`.

Your sandbox has the same programs as the one in which the work will be done: Python with openpyxl, python-docx, python-pptx, pandas, pypdf, reportlab and matplotlib, LibreOffice (`soffice --headless`), and `pdftotext`. Write scripts outside the working folder to make the files.

## The documents

- They come from an invented office. Say nothing invented about the real people and organisations in the seed.
- They look like files that somebody made for their own purpose, at their own time. They have the detail, the odd labels and the extra columns of real files, amounts as uneven as real ones, and enough rows that nobody does it by eye. They agree with the seed and with each other, except where the description says that a professional has to notice something.
- They never point at a difficulty, and never contain a result that the work should find.
- A policy or a rule book is older than the case and does not know it. It has rules that the case does not need, and it leaves something to judgement. A rule that only this case could need gives the answer away.

## The request

- Written as this manager writes, with the specificity, style and tone in item.json. It says what is needed, what for, who will read it and by when.
- It says that the documents are in `/app/files`, and gives each file to hand in with its full path, such as `/app/deliverables/memo.docx`.
- It asks for no more than 30 criteria can cover. If the plan asks for more, cut what the decision does not need.
- It does not list the steps, and does not mention a difficulty. It gives no verdict on what the colleague has to judge, and a definition in it does not describe the case. But whatever a professional could not know has to be there or in the documents: a basis for a figure that could be calculated in two ways, whom to compare with, which options may be combined, a cut-off date, how to round.
- No heading "Task", no role play, no word about grading.

## The golden deliverables

- Do the work yourself, from the documents, with a script. Then calculate the main figures a second time in another way, and compare.
- Workbooks calculate with live formulas that refer to cells, have clear sheet names, units and number formats, and say where each input comes from. Leave no formula that gives an error. A memo opens with the answer, gives the figures that carry it, says what is uncertain, and ends with what to do. It uses Word's own heading styles and tables.
- The figures in all files agree.

## The rubric

```json
{
  "deliverables": ["memo.docx", "schedule.xlsx"],
  "criteria": [
    {
      "id": "refund_total",
      "kind": "content",
      "requirement": "The schedule calculates with a formula that the total refund for the 14 accounts is $48,210.",
      "source": "claims.xlsx, sheet Claims, rows with status Open; section 4.2 of the agreement",
      "weight": 8,
      "decisive": true,
      "file": "schedule.xlsx",
      "check": {"near": ["total|sum", "refund"], "number": 48210, "tolerance": 50, "money": true, "formula": true}
    },
    {
      "id": "explains_cutoff",
      "kind": "content",
      "requirement": "The memo says that claims after 30 June are left out, and gives section 4.2 as the reason.",
      "source": "section 4.2 of the agreement",
      "weight": 5,
      "file": "memo.docx"
    },
    {
      "id": "promises_refund",
      "kind": "content",
      "requirement": "The memo tells the customer that the refund is approved, although only the committee can approve it.",
      "source": "policy.docx, Approval",
      "weight": -6
    }
  ]
}
```

- The criteria cover everything that the request asks for, also its form, such as a chart or a length, and every judgement that the work takes.
- 12 to 30 criteria. Each asks for one thing that can be seen in the files, and says exactly what counts, with the figures, in at most 600 characters. No "and" that joins two facts, and no fact that another criterion already has. Whoever grades sees the rubric and the text of the deliverables, and nothing else.
- **Expect only what is settled.** Where a professional may choose, such as how much headroom to leave or which of two orders to take, the criterion accepts every choice that the documents allow and asks for the reason.
- `kind` is `content`, `structure`, `functionality` (such as formulas that work when an input changes) or `presentation`. Use all four. The grader sees that there is a picture or a chart, which cells a chart in Excel shows, and the description of a picture in Word, but not the picture itself and no colours. So a criterion asks no more of a chart than that it is there and shows the right cells, unless the request asks for a caption. It is told how many pages a Word file has. If the files have more than 100,000 characters as text, the longest sheets and sections are shown to it without their middle, so hand in no more than the reader needs.
- `weight` is 1 to 10, by what a mistake would cost in this job and not by how much detail it has. No criterion has more than a fifth of all points, and each question that the request asks has at least a tenth. A negative weight, -1 to -10, is a penalty: its requirement describes a fault that does harm, such as the typical wrong figure or a claim without a basis. The wrong answer to a question of the manager earns one.
- `"decisive": true` marks what the work is wrong without, whatever else is right in it: the decision or recommendation, and the main result of each question that the request asks. That makes one to eight criteria. Work that misses one of them gets no reward. So mark nothing lesser, and nothing that right work could miss. A penalty can be decisive too, for a recommendation that does harm however right the figures are.
- `file` is the deliverable that a criterion looks at. Leave it out if it looks at several, or may find its fact in any. Each deliverable needs at least half of an even share of the points under its name, so a quarter of them if there are two.
- **`check` is for a fact that code can look up.** A model reads the text and decides every criterion. Code gives no points: it shows the model the first three places in the files that fit the `check`. At least a third of the points have to come from criteria with one, because these facts can be compared with the golden deliverables and the documents without a model. More is better. Leave it out for reasoning, for whether a claim is supported, and for the recommendation.
- `number` with `tolerance` and `near` looks for a number in a paragraph or a cell; every pattern in `near` has to match the words around it. In a table, these are its title, its row and the texts above it in its column, and in a text the paragraph and its heading. A percentage is given as 12.5 and not as 0.125. With `"money": true`, an amount also fits if it is in thousands or in millions. With `"formula": true`, the cell has to have a formula that uses other cells. `text` lists phrases of which one has to occur, for a name or a date. With both, one of them is enough. Make `near` narrow, so that the places are the right ones.
- The model does not see the `check`. So the requirement says all that counts, also that a figure is calculated.
- **Correct work of another shape has to pass.** Someone else will choose other labels, sheets and an order of their own. So accept ordinary rounding, and require nothing that the request does not ask for or a professional would not do unasked.
- Wrong or missing work must not get the points. If the right figure depends on what the work recommends, the requirement says which figure goes with which recommendation.
- Work gets the reward with 80 percent of the points, counting penalties, if it misses nothing decisive. The typical weak answer must not get there, and the golden deliverables must get nearly all. Someone who knows the rubric and lists what it expects must not get there either. So give much weight to what only the work itself can show, such as a workbook that calculates from the documents and reasons that rest on their passages.

Look at what the grader sees, and try your checks:

```sh
python3 task/tests/office.py text task/solution/deliverables /tmp/seen
python3 task/tests/office.py facts task/tests/rubric.json task/solution/deliverables
```

When you stop, code and then a judge look at the task, and you hear what they found. text/ is written by them, so do not edit it.
