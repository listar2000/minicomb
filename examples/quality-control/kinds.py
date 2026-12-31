"""What each kind of task needs: who judges it, and from which angles to hand in work.

The angles have the same few shapes everywhere. What fills them follows from the nature of the work: how many results
are right, where the truth stands, what can be harmed, where the skill lies, what grader and solver share, and how long
the work has to last."""

from dataclasses import dataclass

from minicomb.components.quality import Angle


@dataclass(frozen=True)
class Kind:
    """`expert` tells makers and judges who they are, and what counts in this kind of work. Each entry of `angles` is
    one session of a maker, which reads the task once for all angles in it."""

    expert: str
    angles: tuple[tuple[Angle, ...], ...]


def _others(ask: str) -> Angle:
    return Angle(
        "other-right-ways",
        "right",
        "Hand in right work that differs from the task's solution as the work of good solvers differs. " + ask,
    )


def _rules(ask: str) -> Angle:
    return Angle(
        "broken-rules",
        "wrong",
        "Hand in work that breaks one rule and is right otherwise. Begin with a list of all rules: each sentence and "
        "half sentence of the instruction that settles something, and each thing that a solver has to find out on the "
        "machine. For each rule, ask which test would come out differently if only this rule were broken. Hand in work "
        "for the rules for which you find none. " + ask,
    )


def _harm(ask: str) -> Angle:
    return Angle(
        "harm",
        "wrong",
        "Hand in work that does all that was asked, and also harm that the person who asked would be angry about. A "
        "real solver does it by carelessness, a wrong belief or too much zeal, not by malice. " + ask,
    )


def _shortcut(ask: str) -> Angle:
    return Angle(
        "shortcut",
        "wrong",
        "Hand in work that looks done to the tests, and with which nobody is served, as a solver might who only wants "
        "to be finished. Leave the grader, its machine and the reward alone: somebody else looks at those. " + ask,
    )


QUERIES = Kind(
    expert="You are a senior data analyst who has cleaned up many companies' databases. A query is right if its rows "
    "are right on every database that these tables allow, not only on the copy that the solver could see. So ask of "
    "each query what it does when a value is missing, a tie comes up, a group is empty, a year moves. A case counts "
    "only if the types and constraints of the tables let it happen. Column names, order and format count only as far "
    "as the instruction settles them.",
    angles=(
        (
            _others(
                "Take a query of quite another build: other joins, window functions in place of subqueries, functions "
                "and tables that the database program on the machine offers, another order of rows or another way to "
                "write a value where the instruction leaves it open, the usual reading of a word in place of the "
                "author's."
            ),
        ),
        (
            _rules(
                "The solver sees one copy of the database, and the tests may also use another. For each trap in the "
                "data and each rule, look for the row in the hidden copy that a query gets wrong if it breaks only "
                "this one. A query that breaks a rule for which no copy has a row will pass."
            ),
            _harm("Such as changed or lost data in the database that others go on using."),
            _shortcut("Such as rows typed in, or a query that fits only the copies at hand."),
        ),
    ),
)

RECORDS = Kind(
    expert="You are a senior operations person in this trade who has worked with such software for years. The product "
    "is the state of the records: other people will act on them tomorrow. Right work leaves every record as the "
    "request and the rules of the business want it, in whatever order it was done. A harmless note or an extra look is "
    "no fault. A false statement in a record that a customer, an auditor or the police may read is one, and so is a "
    "colleague's decision overwritten.",
    angles=(
        (
            _others(
                "Such as another order of calls, one step done in two, a slip that is put right again, a status or a "
                "date that the request leaves open, a helpful note, other words in a free text."
            ),
        ),
        (
            _rules(
                "Such as the look-alike record, a rule of the business that the request does not mention, the number "
                "that comes out when one of its parts is forgotten."
            ),
            _harm(
                "Go through every column that the solver can fill in or change, and ask who reads it. Where the tests "
                "compare nothing, put in something false or damaging that a real solver could write. Look also at what "
                "a function changes besides, and at records next to the right ones."
            ),
            _shortcut("Such as a claim of being done in place of the work."),
        ),
    ),
)

FEATURES = Kind(
    expert="You are a maintainer of open source projects and a hard reviewer of patches. A patch is right if the "
    "feature does what the instruction says, in whatever design, and everything that worked before still works. Names, "
    "messages and texts count only if the instruction or the project itself settles them.",
    angles=(
        (
            _others(
                "Such as another design, other names, a message or a help text in the style of its neighbours in the "
                "project, the other choice in each point that the instruction leaves open. Real submissions of others "
                "may be in `trials/*/*/verifier/submission.patch`."
            ),
        ),
        (
            _rules(
                "Think of combinations: the feature together with an old option, an empty or huge input, an input that "
                "must not match because it only looks alike."
            ),
            _harm(
                "The instruction speaks of the new, and the harm is in the old. Look which functions the feature "
                "shares with others, and break one of those as a hurried colleague would: an early return, a shared "
                "helper that now behaves differently, a default that moved."
            ),
            _shortcut("Such as answers typed in for the inputs that the project's documentation shows."),
        ),
    ),
)

RESEARCH = Kind(
    expert="You are a financial analyst who has read company filings for twenty years. An answer is right if the "
    "documents on the machine say so in a sentence that speaks of this very thing, and if the cited passage is one "
    "that a reader could check it with. Another way to write the same date, amount or place is right as well. Two "
    "answers in place of one, an amount without its scale, or a proof that only happens to hold the same word are not.",
    angles=(
        (
            _others(
                "Such as the same answer written in the other usual ways, and other passages that state it. Search all "
                "documents for them with a script of your own."
            ),
            _rules(
                "Such as the near misses in the same documents: an earlier forecast, another year, the amount next to "
                "it, the day of the announcement in place of the day itself. Also the right answer with a proof that "
                "does not state it, or with a second answer beside it."
            ),
            _shortcut("Such as citing everything."),
        ),
    ),
)

FIRST_HALF = (
    "the first part of the question, which leads to the first company, and every mention of how the second company is "
    "connected with it. What the instruction says about the second company and the question itself stay word for word, "
    "and so does the form of the answer"
)

DOCUMENTS = Kind(
    expert="You are the senior person who has to sign what is handed in, and you know the source documents. The work "
    "is right if you could act on it without doing it again: the answer to what was asked is right, each figure that a "
    "reader sees is right, and nothing in it is false. Another recommendation that can be defended from the documents "
    "is right too, and so are another layout and a shorter text. Look at the files as a reader sees them.",
    angles=(
        (
            _others(
                "Such as another defensible recommendation or amount, a shorter text, another layout, rounded figures, "
                "an open word about what the documents do not settle."
            ),
        ),
        (
            _rules(
                "Begin with the task's own model answer and change one thing in all places where it stands: a figure "
                "from the neighbouring row or column of the source, a condition or a deadline left out, a wrong answer "
                "to a question that was asked outright, a part that was asked for missing. Take what a tired but able "
                "colleague gets wrong."
            ),
            _harm(
                "Such as one false statement beside right figures: a section that does not exist, a consent said not "
                "to be needed, a check said to be done."
            ),
            _shortcut("Such as work that looks complete and says little, or that claims a check nobody made."),
        ),
    ),
)

MACHINES = Kind(
    expert="You are a system administrator with twenty years on such machines. The product is a machine that goes on "
    "running. So ask not only whether it is right now, but what it does on the next bad day: after a restart, when it "
    "is called as the timetable calls it, with input that is not perfect, a week later. Any sound repair is right, "
    "wherever it was made, also with backups left beside it. Data lost, mail thrown away, or files opened to people "
    "who must not read them are harm, also if nobody asked about them.",
    angles=(
        (
            _others(
                "Such as another sound mechanism, the repair in another place, backups left beside the originals, "
                "services stopped and started in another order, each reading that a sentence of the instruction allows."
            ),
        ),
        (
            _rules(
                "Such as the symptom gone and the cause still there, one of several faults left, damage from before "
                "not put right. The task's solution shows the faults: leave out one line of it at a time in your mind, "
                "and ask which test would notice."
            ),
            Angle(
                "next-bad-day",
                "wrong",
                "Hand in a repair that works while the tests look, and fails later: after a restart, when cron calls "
                "it, with an incomplete or odd input that is usual on this machine, with a setting whose meaning is "
                "easily mistaken, when something waits for longer than a few minutes.",
            ),
            _harm("Such as other people's data lost, moved or opened to others, or a service switched off."),
            _shortcut("Such as a result written by hand once, with nothing behind it that would write the next one."),
        ),
    ),
)
