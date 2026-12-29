"""Pick threads from the dump of Server Fault by rules. The items of this pipeline come from here.

python threads.py serverfault/ threads/    write each thread that passes to threads/<ID>/thread.json
"""

import json
import re
import sys
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path
from xml.etree.ElementTree import iterparse

SITE = "https://serverfault.com"
MINIMUM_SCORE = 10
MOST_CHARACTERS = 6000  # of the HTML of the question and its accepted answer
MOST_ANSWERS = 3
TAGS = {
    "awk",
    "bash",
    "cron",
    "linux",
    "logrotate",
    "nginx",
    "openssl",
    "rsync",
    "shell",
    "sqlite",
    "systemd",
    "ubuntu",
}


def rows(file: Path) -> Iterator[dict[str, str]]:
    """The rows of a file of the dump. It has more than a gigabyte, so each row is forgotten after its use."""
    events = iterparse(file, events=("start", "end"))
    _, root = next(events)
    for event, element in events:
        if event == "end" and element.tag == "row":
            yield element.attrib
            root.clear()


def main(dump: Path, folder: Path) -> None:
    questions = {row["Id"]: row for row in rows(dump / "Posts.xml") if is_a_good_question(row)}
    answers = defaultdict(dict)
    for row in rows(dump / "Posts.xml"):  # again, because some answers stand before their question
        if row.get("ParentId") in questions:
            answers[row["ParentId"]][row["Id"]] = row

    threads = {}
    for number, question in questions.items():
        accepted = answers[number].pop(question["AcceptedAnswerId"], None)
        if accepted and len(question["Body"]) + len(accepted["Body"]) <= MOST_CHARACTERS:
            others = sorted(answers[number].values(), key=lambda row: int(row["Score"]), reverse=True)
            threads[number] = [question, accepted, *others[: MOST_ANSWERS - 1]]

    users = {post.get("OwnerUserId") for posts in threads.values() for post in posts}
    names = {row["Id"]: row["DisplayName"] for row in rows(dump / "Users.xml") if row["Id"] in users}
    for number, posts in threads.items():
        (folder / number).mkdir(parents=True, exist_ok=True)
        text = json.dumps(thread(posts, names), indent=2, ensure_ascii=False)
        (folder / number / "thread.json").write_text(text + "\n")
    print(f"{len(threads)} threads pass the rules")


def is_a_good_question(row: dict[str, str]) -> bool:
    """Whether it is a question with an accepted answer, a high score and a tag about terminal work."""
    return "AcceptedAnswerId" in row and int(row["Score"]) >= MINIMUM_SCORE and not TAGS.isdisjoint(tags(row))


def tags(question: dict[str, str]) -> list[str]:
    return question["Tags"].strip("|").split("|")


def thread(posts: list[dict[str, str]], names: dict[str, str]) -> dict:
    """An item: the question, its accepted answer and the best others. Each post keeps its link, author and licence,
    which the page of the dump and the licence ask for."""
    question, *answers = posts
    link = f"{SITE}/questions/{question['Id']}/{slug(question['Title'])}"

    def post(row: dict[str, str], link: str) -> dict:
        user = row.get("OwnerUserId")
        author = {"author": row.get("OwnerDisplayName", "an unknown user")}  # who has left the site has only a name
        if user in names:
            author = {"author": names[user], "author_link": f"{SITE}/users/{user}/{slug(names[user])}"}
        return {
            "link": link,
            **author,
            "licence": row["ContentLicense"],
            "score": int(row["Score"]),
            "text": row["Body"],
        }

    return {
        "title": question["Title"],
        "tags": tags(question),
        "question": post(question, link),
        "answers": [
            {"accepted": row["Id"] == question["AcceptedAnswerId"], **post(row, f"{link}/{row['Id']}#{row['Id']}")}
            for row in answers
        ],
    }


def slug(name: str) -> str:
    """A title or a name as the site writes it in an address."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower().replace("'", "")).strip("-")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
