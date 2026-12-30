"""Private preview plugin: exact node IDs and setup/call/teardown outcomes."""

import json
from pathlib import Path

# The preview installs this file in tests/, beside the pipeline's adapter.
from runtime_adapter import NAME

_cases = {}
_OPTION = f"--{NAME}-preview-report"


def pytest_addoption(parser):
    parser.addoption(_OPTION, default="/logs/verifier/preview-cases.json")


def pytest_runtest_logreport(report):
    case = _cases.setdefault(report.nodeid, {"nodeid": report.nodeid, "status": "incomplete"})
    if report.failed:
        case["status"] = "failed"
    elif report.skipped and case["status"] != "failed":
        case["status"] = "skipped"
    elif report.when == "call" and report.passed and case["status"] == "incomplete":
        case["status"] = "passed"


def pytest_sessionfinish(session, exitstatus):
    Path(session.config.getoption(_OPTION)).write_text(
        json.dumps({"exitstatus": int(exitstatus), "cases": list(_cases.values())})
    )
