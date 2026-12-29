"""Compare an answer with the truth, and the chunks it cites with the evidence.

The pipeline uses this to refuse truths that nobody could grade, and each finished task has a copy as its grader.
"""

import json
import re
import sys
import unicodedata
from pathlib import Path

SCALES = {"thousand": 1e3, "million": 1e6, "billion": 1e9, "trillion": 1e12}
SHORT_SCALES = {"k": 1e3, "m": 1e6, "b": 1e9, "bn": 1e9}
UNITS = {"$": "$", "dollar": "$", "usd": "$", "€": "€", "euro": "€", "eur": "€", "£": "£", "pound": "£", "gbp": "£"}
UNITS |= {"%": "%", "percent": "%", "per cent": "%"}
AMOUNT = re.compile(
    rf"([$€£]|usd|eur|gbp)?\s*(\d[\d,]*|(?=\.\d))(\.\d+)?"  # `$.90` is an amount too.
    rf"[\s-]*({'|'.join(SCALES)}|(?:{'|'.join(SHORT_SCALES)})\b)?\s*({'|'.join(map(re.escape, UNITS))})?"
)
MONTHS = [
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
]

_MONTH = "|".join(MONTHS + [name[:3] for name in MONTHS] + ["sept"])
_DAY = r"\d{1,2}(?:st|nd|rd|th)?"
WHOLE_DATE = re.compile(
    rf"(?:19|20)\d\d(?:-(?:0?[1-9]|1[0-2])(?:-\d{{1,2}})?)?|\d{{1,2}}/\d{{1,2}}/\d{{4}}"
    rf"|(?:{_DAY} (?:of )?)?(?:{_MONTH})\b\.?(?: {_DAY})?(?: ?,? ?(?:of )?(?:19|20)\d\d)?",
    re.IGNORECASE,
)
_STATES = """AL Alabama, AK Alaska, AZ Arizona, AR Arkansas, CA California, CO Colorado, CT Connecticut, DE Delaware,
DC District of Columbia, FL Florida, GA Georgia, HI Hawaii, ID Idaho, IL Illinois, IN Indiana, IA Iowa, KS Kansas,
KY Kentucky, LA Louisiana, ME Maine, MD Maryland, MA Massachusetts, MI Michigan, MN Minnesota, MS Mississippi,
MO Missouri, MT Montana, NE Nebraska, NV Nevada, NH New Hampshire, NJ New Jersey, NM New Mexico, NY New York,
NC North Carolina, ND North Dakota, OH Ohio, OK Oklahoma, OR Oregon, PA Pennsylvania, RI Rhode Island,
SC South Carolina, SD South Dakota, TN Tennessee, TX Texas, UT Utah, VT Vermont, VA Virginia, WA Washington,
WV West Virginia, WI Wisconsin, WY Wyoming"""
STATES = dict(state.split(maxsplit=1) for state in _STATES.casefold().split(","))


def same(truth: str, answer: str, kind: str) -> bool:
    """Whether `answer` says what `truth` says, in whatever way it is written."""
    if not is_readable(truth, kind):
        return False
    if kind == "date":  # An answer may be more exact than the truth, but not less.
        return all(asked in (None, given) for asked, given in zip(_date(truth), _date(answer), strict=True))
    if kind == "location":  # `Lyon`, `Lyon, France` and `the city of Lyon` are the same place.
        return _place(truth) == _place(answer) and len({_state(truth), _state(answer)} - {""}) < 2
    # `600 million` is taken for `$600 million`, but `$600`, `600%` and `€600 million` are something else.
    if not (found := _number(answer)) or _date(answer)[1]:
        return False
    (asked, step, unit), (given, _, given_unit) = _number(truth), found
    return abs(given - asked) <= step / 2 * 1.000001 and (unit == given_unit or not unit or not given_unit)


def is_readable(text: str, kind: str) -> bool:
    """Whether `text` can be a truth, which is one place, number or date, and `same` compares all of it."""
    if kind == "date":  # Of `early 2026` or `the third quarter of 2025`, only the year would be compared.
        return bool(WHOLE_DATE.fullmatch(" ".join(text.split())))
    if kind == "location":
        return bool(_place(text))
    return len(AMOUNT.findall(text.lower())) == 1 and not _date(text)[1]


def _number(text: str) -> tuple[float, float, str] | None:
    """The first number in `text`, what one step of its last digit is worth, and its unit."""
    found = AMOUNT.search(text.lower())
    if not found:
        return None
    before, whole, decimals, scale, after = (part or "" for part in found.groups())
    size = (SCALES | SHORT_SCALES).get(scale, 1.0)
    value = float(whole.replace(",", "") + decimals) * size
    return value, size * 10.0 ** -len(decimals[1:]), UNITS.get(before or after, "")


def _date(text: str) -> tuple[int | None, int | None, int | None]:
    """Year, month and day, as far as `text` has them."""
    text = text.lower()
    if found := re.search(r"\b(\d{4})-(\d{1,2})(?:-(\d{1,2}))?\b", text):
        return int(found[1]), int(found[2]), int(found[3]) if found[3] else None
    if found := re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", text):  # As Americans write it.
        return int(found[3]), int(found[1]), int(found[2])
    year = re.search(r"\b(?:19|20)\d\d\b", text)
    words = re.findall(r"[a-z]{3,}", text)
    month = next((n for word in words for n, name in enumerate(MONTHS, 1) if name.startswith(word)), None)
    day = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\b", text) if month else None
    return int(year[0]) if year else None, month, int(day[1]) if day else None


def _place(text: str) -> str:
    """The name before the first comma, without accents, signs and words such as `the city of`."""
    text = unicodedata.normalize("NFKD", text.split(",")[0]).casefold()
    text = " ".join(re.sub(r"[^\w\s]", "", text).split())
    return re.sub(r"^(the )?((city|state|province|county|republic|commonwealth) of )?", "", text)


def _state(text: str) -> str:
    """The state of the U.S. after the first comma, if one is there: `Brooklyn, NY` is not `Brooklyn, Ohio`."""
    parts = [_place(part) for part in text.split(",")[1:]]
    return next((STATES.get(part, part) for part in parts if part in {*STATES, *STATES.values()}), "")


def score(expected: dict, handed_in: object) -> dict[str, float]:
    """The reward, and Chroma's measures: a fact counts as found when any of the chunks that state it is cited."""
    handed_in = handed_in if isinstance(handed_in, dict) else {}
    answer, chunks = handed_in.get("answer"), handed_in.get("chunks")
    cited = {str(chunk).strip() for chunk in chunks} if isinstance(chunks, list) else set()
    facts = [set(fact) for fact in expected["facts"]]
    recall = sum(bool(fact & cited) for fact in facts) / len(facts)
    precision = len(cited & set().union(*facts)) / len(cited) if cited else 0.0
    is_right = same(expected["truth"], str(answer), expected["kind"])
    is_shown = bool(cited & set(expected["answer_chunks"]))
    return {
        "reward": float(is_right and is_shown),
        "answer_right": float(is_right),
        "final_answer_found": float(is_shown),
        "recall": round(recall, 4),
        "precision": round(precision, 4),
        "f1": round(2 * recall * precision / (recall + precision), 4) if recall + precision else 0.0,
    }


def main() -> None:
    expected, answer, reward = map(Path, sys.argv[1:])
    try:
        handed_in = json.loads(answer.read_text())
    except (OSError, ValueError) as error:
        handed_in = None
        print(f"{answer} cannot be read: {error}")
    scores = score(json.loads(expected.read_text()), handed_in)
    print(json.dumps({"handed_in": handed_in, "scores": scores}, ensure_ascii=False, indent=2))
    reward.write_text(json.dumps(scores))


if __name__ == "__main__":
    main()
