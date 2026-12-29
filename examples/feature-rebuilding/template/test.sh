#!/bin/bash
# The reward is 1 if every test in coverage.json printed `PASS <name>`, and no line has a FAIL or another name.
cd /app
git add --all --intent-to-add
git diff "$(git rev-list --max-parents=0 HEAD)" > /logs/verifier/submission.patch
timeout 1500 bash /tests/run.sh > /tmp/run.txt 2>&1
cat /tmp/run.txt
python3 - <<'END'
import json

names = json.load(open("/tests/coverage.json"))
said = {"PASS": set(), "FAIL": set()}
for line in open("/tmp/run.txt", errors="replace"):
    verdict, _, rest = line.rstrip().partition(" ")
    if verdict in said and rest:  # After a colon comes what went wrong. A name may have a colon too.
        known = [name for name in names if rest == name or rest.startswith(f"{name}:")]
        said[verdict].add(max(known, key=len, default=rest[:200]))
ran = said["PASS"] | said["FAIL"]
failed = [name for name in names if name in said["FAIL"]]
silent = [name for name in names if name not in ran]
unknown = sorted(ran - names.keys())
told = {"failed": failed, "silent": silent, "unknown": unknown}
print("\nFailed: {failed}\nPrinted neither PASS nor FAIL: {silent}\nNot in coverage.json: {unknown}".format(**told))
json.dump(told, open("/logs/verifier/tests.json", "w"))
open("/logs/verifier/reward.txt", "w").write("0" if any(told.values()) else "1")
END
