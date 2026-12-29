"""Draw blueprints from values.toml, as the first stage of NVIDIA's recipe does: python draw.py FOLDER COUNT SEED"""

import json
import random
import sys
import tomllib
from pathlib import Path

VALUES = tomllib.loads((Path(__file__).parent / "values.toml").read_text())
PAIRS = {
    "industry_sector": "topic",
    "sql_complexity": "sql_concept",
    "sql_task_type": "sql_task_concept",
    "data_quality_challenge": "data_quality_concept",
    "knowledge_dependency": "knowledge_concept",
}


def blueprint(dice: random.Random) -> dict[str, str]:
    drawn = {}
    for kind, detail in PAIRS.items():
        # A beginner's concept gets no analytics, so the kind of task depends on what was drawn before.
        choices = VALUES["task_types_at"][drawn["sql_complexity"]] if kind == "sql_task_type" else list(VALUES[kind])
        drawn[kind] = dice.choice(choices)
        drawn[detail] = dice.choice(VALUES[kind][drawn[kind]])
    for style in ("instruction_style", "linguistic_register", "politeness_level"):
        drawn[style] = dice.choice(VALUES[style])
    return drawn


if __name__ == "__main__":
    folder, count, seed = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
    dice = random.Random(seed)
    for number in range(1, count + 1):
        drawn = blueprint(dice)
        item = folder / f"{number}-{drawn['topic'].lower().replace(' ', '-')}"
        item.mkdir(parents=True)
        (item / "blueprint.json").write_text(json.dumps(drawn, indent=2) + "\n")
