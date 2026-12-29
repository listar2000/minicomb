"""Ask verify.py about two states of the database and an answer: `grade.py INITIAL FINAL ANSWER`.

Print what it returns. Exit with 0 for `complete`, 3 for `others`, and 1 when verify.py fails.
"""

import json
import sys
from pathlib import Path

from verify import verify_task_completion

initial, final, answer = sys.argv[1:]
try:
    said = json.loads(Path(answer).read_text())
except (OSError, ValueError):
    said = None
verdict = verify_task_completion(initial, final, said if isinstance(said, dict) else {})
print(json.dumps(verdict, indent=1, default=str))
sys.exit({"complete": 0, "others": 3}[verdict["result"]])
