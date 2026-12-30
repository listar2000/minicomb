"""Reject a trivial control after its first failed test, retaining verifier cleanup."""

import sys
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, "/tests")
from verify import main

if __name__ == "__main__":
    logs = Path("/logs/verifier")
    try:
        main(("--maxfail=1", "/tests"))
        cases = list(ET.parse(logs / "results.xml").iter("testcase"))
        errors = [error for case in cases for error in case.findall("error")]
        if not cases or any(not error.get("message", "").startswith("failed on setup with ") for error in errors):
            raise RuntimeError("Control did not produce a valid test verdict")
        # An empty server fails its startup fixture; the native baseline must still pass every case.
        if errors or any(case.find("failure") is not None for case in cases):
            sys.stdout.write("Control rejected; reward covers only the executed tests.\n")
        elif float((logs / "reward.txt").read_text()) != 1:
            raise RuntimeError("Control stopped without a failing test or a complete pass")
    except BaseException:
        for name in ("reward.txt", "reward.json"):
            (logs / name).unlink(missing_ok=True)
        raise
