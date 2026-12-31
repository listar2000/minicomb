"""Make an input file with one item for each thread, from the files that ../terminal-tasks/threads.py writes.

python to_inputs.py threads/ > inputs.json
"""

import json
import sys
from pathlib import Path


def as_text(thread: dict) -> str:
    """The thread as a model reads it. The licence asks for the link and the author of each post."""

    def section(heading: str, post: dict) -> str:
        author = f"{post['author']} <{post.get('author_link', 'no longer on the site')}>"
        return f"## {heading}\n\nBy {author}, {post['licence']}, <{post['link']}>\n\n{post['text'].strip()}"

    parts = [f"# {thread['title']}", f"Tags: {', '.join(thread['tags'])}", section("Question", thread["question"])]
    for answer in thread["answers"]:
        parts.append(section("The accepted answer" if answer["accepted"] else "Another answer", answer))
    return "\n\n".join(parts) + "\n"


if __name__ == "__main__":
    files = sorted(Path(sys.argv[1]).glob("*.json"), key=lambda file: int(file.stem))
    items = [{"output": file.stem, "prompt": as_text(json.loads(file.read_text()))} for file in files]
    lines = ",\n".join(json.dumps(item, ensure_ascii=False) for item in items)
    print(f'{{"items": [\n{lines}\n]}}')
