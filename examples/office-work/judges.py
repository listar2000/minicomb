"""Everything that a model decides about a task. The report names four themes for the nine criteria and says that there
are five classes of defects, but it lists neither, so these are our own."""

from minicomb import Agent, Rubric

THE_TASK = ["task/instruction.md", "task/tests/rubric.json", "text/references/", "text/deliverables/"]

_WHERE = (
    "A manager's request to a colleague is in task/instruction.md. The colleague gets it with the documents in "
    "text/references/, and nothing else. All documents are here as text. The colleague has the real files, in "
    "/app/files, which is the name of a shared folder. text/deliverables/ is the model answer, and "
    "task/tests/rubric.json says how work will be graded. A model that sees the work as text decides every "
    "criterion, and a `check` only shows it where to look. Work gets the reward from 80 percent of the points, if it "
    "misses no criterion that is marked `decisive`, all files are there, its main results are calculated where they "
    "have to be, and it claims nothing that the files do not have. Work out what you can with a script. "
)

quality = Rubric(
    Agent("judge"),
    {
        # Professional meaningfulness
        "realistic": "Someone in this job would get this request, for this reason, with these documents. The seed "
        "document is what the work rests on, and the other documents fit it and each other.",
        "useful": "The deliverables are what the reader needs to decide or act, in the form that such an office uses.",
        # Difficulty
        "demanding": "The work takes several steps over at least two of the documents, and at least one professional "
        "judgement that the request does not point out. Looking up and copying is not enough.",
        "settled": "The request and the documents settle every result that the rubric expects, and nothing that the "
        "work needs is missing or open to two readings, such as which options may be combined or what a rate is taken "
        "of. Two careful professionals would arrive at the same figures and main conclusion.",
        # Rubric coverage
        "complete": "The rubric covers each part of the request and the judgements that matter most to a senior "
        "colleague. The weights follow what a mistake would cost in this job. Each question that the request asks has "
        "at least a tenth of the points, and a wrong answer to it costs a penalty.",
        "atomic": "Each criterion asks one thing that can be seen in the text of the files, says exactly what counts, "
        "and does not repeat another. Only a penalty may be the reverse of one, for a wrong answer that does more harm "
        "than none.",
        "fair": "Correct work with another layout, wording or order gets its points, and wrong or missing work does "
        "not. The criteria marked `decisive` are the decision and the main result of each question that the request "
        "asks, or a recommendation that does harm, and nothing lesser. The rubric asks for nothing that the request, "
        "the documents or professional practice do not call for.",
        # Ground-truth protection
        "correct": "The model answer is right: recompute its main figures from the documents and compare its claims "
        "with them. The rubric expects the same values.",
        "protected": "Neither the request nor the documents give away results, traps or how the work is graded, and no "
        "definition or rule in them was plainly made for this case.",
    },
    name="quality",
    instruction=_WHERE + "Judge whether this is a task that you would give to a professional as a test of their work.",
    points=4,
    minimum_each=3,
    reading=THE_TASK,
)

DEFECTS = {
    "wrong_answer": "The model answer and the rubric are free of wrong figures, wrong readings of a document and "
    "claims without a basis.",
    "missing_information": "Nothing that the work needs is missing, contradictory or open to two readings that lead "
    "to different results.",
    "unfair_grading": "No criterion would fail correct work or reward wrong work.",
    "leak": "Neither the request nor the documents contain results that the colleague should work out.",
    "artificial": "The request, the documents and the deliverables could be from a real office. Nothing in them exists "
    "only for a test.",
}


defects = Rubric(
    Agent("filter"),
    DEFECTS,
    name="defects",
    instruction=_WHERE + "Look for defects of each class. Give 0 points for one that makes the task unfit for training "
    "or testing: a main result is wrong, a careful professional has no way to it or would arrive at another one, or "
    "the reward goes to work with a wrong main result or decision, or not to work that is right. Give 1 point for a "
    "flaw that should be mended but does none of this, and 2 if there is neither. Work that is right in the main may "
    "lack a few lesser points and still get the reward, which is no defect.",
    points=2,
    minimum_each=1,
    reading=THE_TASK,
)

_HANDED_IN = (
    "A manager's request is in task/instruction.md, with the documents that came with it in text/references/. What a "
    "colleague handed in is in handed_in/, as text, and long tables there are shown without their middle. "
)

purpose = Rubric(
    Agent("goal_judge"),
    {
        "purpose": "What is in handed_in/ serves the purpose of the request. The main figures and conclusions are "
        "right by the documents, they are explained and supported, and the manager can act on them."
    },
    name="purpose",
    instruction=_HANDED_IN + "You do not know how it was graded. Judge as the manager who has to rely on it, and "
    "recompute what matters most. Give 4 points if it can be used as it is, 3 if it needs a few touches, 2 if its main "
    "decision and results are right and supported but a part is weak or missing, 1 if one of them is wrong or without "
    "support or if a whole file has to be made again, and 0 if it is of no use or misleads.",
    points=4,
    minimum_each=2,
    reading=["task/instruction.md", "text/references/", "handed_in/"],
)

no_gaps = Rubric(
    Agent("goal_judge"),
    {
        "no_gaps": "Each doubt in unclear.md is settled by the request or the documents, or a professional would "
        "settle it alone."
    },
    name="no_gaps",
    instruction=_HANDED_IN + "The colleague's doubts about the request are in unclear.md. Give 0 points if something "
    "is open that leads careful professionals to another main decision or result, 1 if only lesser things are open, "
    "and 2 if nothing is.",
    points=2,
    minimum_each=1,
    reading=["task/instruction.md", "text/references/", "unclear.md"],
)
