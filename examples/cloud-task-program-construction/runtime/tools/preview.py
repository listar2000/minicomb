"""Bounded native-only preview; evidence for authoring, never task qualification."""

import argparse
import ast
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

TRIAL_LIMIT_S = 3600
"""How long the tests of a preview may take."""

FLOCI = ["/opt/floci/floci", "-Dquarkus.http.host=0.0.0.0", "-Dfloci.security.allow-unsafe-network-exposure=true"]
OFF = {f"FLOCI_SERVICES_{name}_ENABLED": "false" for name in ("ECS", "EC2", "EKS")}


def run_here(task: Path, trial: Path, log) -> None:
    """Run the tests once against the real program, in this sandbox, whose image is like that of the tests.

    The pipeline's own trials later run the finished tests in containers of their own.
    """
    for folder in ("/app", "/tests", "/solution", "/logs/verifier"):
        shutil.rmtree(folder, ignore_errors=True)
    for folder in ("/app", "/logs/verifier"):
        Path(folder).mkdir(parents=True)
    for folder in ("tests", "solution"):
        shutil.copytree(task / folder, f"/{folder}")
    shutil.copyfile("/tests/floci_venue.py", "/usr/local/bin/floci-venue")
    os.chmod("/usr/local/bin/floci-venue", 0o755)
    trial.mkdir(parents=True)
    result = {"verifier_result": None, "exception_info": None}
    with tempfile.TemporaryDirectory() as data:
        env = {"PATH": os.environ["PATH"], "FLOCI_STORAGE_PERSISTENT_PATH": data, **OFF}
        floci = subprocess.Popen(FLOCI, cwd=data, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        try:
            for script in ("/tests/runtime-dependencies.sh", "/solution/solve.sh"):
                subprocess.run(["bash", script], stdin=subprocess.DEVNULL, stdout=log, stderr=log, check=True)
            with open("/logs/verifier/test-stdout.txt", "w") as out:
                subprocess.run(
                    ["bash", "/tests/test.sh"], stdin=subprocess.DEVNULL, stdout=out, stderr=out, timeout=TRIAL_LIMIT_S
                )
            result["verifier_result"] = {"rewards": {"reward": float(Path("/logs/verifier/reward.txt").read_text())}}
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            result["exception_info"] = f"{type(error).__name__}: {error}"
        finally:
            floci.kill()
            floci.wait()
    shutil.copytree("/logs/verifier", trial / "verifier")
    (trial / "result.json").write_text(json.dumps(result, indent=2) + "\n")


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def snapshot(root: Path) -> dict:
    """Test bodies can change independently; shared Python, data and runtime invalidate all observations."""
    shared, tests = {}, {}
    for directory in ("task", "public-docs", "tools"):
        for path in sorted((root / directory).rglob("*")):
            name = path.relative_to(root).as_posix()
            if any(
                part in {"__pycache__", ".pytest_cache", "evidence", "previews"}
                for part in path.relative_to(root).parts
            ):
                continue
            if path.is_symlink():
                raise ValueError(f"Preview inputs must not contain symlinks: {name}")
            if not path.is_file():
                continue
            content = path.read_bytes()
            fingerprint = hashlib.sha256(content).hexdigest()
            if (
                name.startswith("task/tests/")
                and (path.name.startswith("test_") or path.name.endswith("_test.py"))
                and path.suffix == ".py"
            ):
                module = path.relative_to(root / "task/tests").as_posix()
                try:
                    tree = ast.parse(content)
                    units = [
                        node
                        for node in tree.body
                        if (isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith("test_"))
                        or (isinstance(node, ast.ClassDef) and node.name.startswith("Test"))
                    ]
                    if not units or len({node.name for node in units}) != len(units):
                        raise ValueError("Dynamic or ambiguous collection")
                    for node in units:
                        tests[f"{module}::{node.name}"] = digest(ast.dump(node))
                    shared[name] = digest([ast.dump(node) for node in tree.body if node not in units])
                except (SyntaxError, UnicodeError, ValueError):
                    tests[module] = fingerprint
                    shared[name] = fingerprint
            else:
                shared[name] = fingerprint
            shared[name + ":mode"] = path.stat().st_mode & 0o777
    shared["preview-policy"] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    context = digest({"files": shared})
    return {"context": context, "tests": tests, "fingerprint": digest([context, tests])}


def matches(node: str, selector: str) -> bool:
    return node == selector or node.startswith((selector + "::", selector + "["))


def receipt(root: Path, saved: dict | None) -> dict | None:
    if not saved:
        return None
    try:
        path = (root / saved["report"]).resolve()
        path.relative_to((root / "previews").resolve())
        content = path.read_bytes()
        report = json.loads(content)
        if (
            hashlib.sha256(content).hexdigest() == saved["sha256"]
            and report["exitstatus"] in (0, 1)
            and report["cases"]
        ):
            return report
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def passed_receipt(root: Path, saved: dict | None, selector: str | None = None) -> bool:
    report = receipt(root, saved)
    if not report:
        return False
    cases = [case for case in report["cases"] if selector is None or matches(case["nodeid"], selector)]
    return (
        bool(cases)
        and all(case["status"] == "passed" for case in cases)
        and (selector is not None or report["exitstatus"] == 0)
    )


def save_cache(path: Path, cache: dict) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(cache, indent=2) + "\n")
    temporary.replace(path)


def observations(root: Path, cache: dict) -> dict:
    cases, reports = set(), set()
    for selector, saved in cache["tests"].items():
        if report := receipt(root, saved):
            cases.update(
                case["nodeid"]
                for case in report["cases"]
                if matches(case["nodeid"], selector) and case["status"] == "passed"
            )
            reports.add(saved["report"])
    return {"passing_cases": sorted(cases), "passing_case_count": len(cases), "evidence": sorted(reports)}


def select_tests(root: Path, selectors: list[str]) -> list[str]:
    selected = []
    for selector in selectors:
        filename, *nodes = selector.split("::")
        path = Path(filename)
        if path.is_absolute() or ".." in path.parts or not filename or filename.startswith("-"):
            raise ValueError(f"Test selector must be relative to task/tests: {selector}")
        source = (root / "task/tests" / path).resolve()
        source.relative_to((root / "task/tests").resolve())
        if not source.is_file() or source.suffix != ".py" or any(not node for node in nodes):
            raise ValueError(f"Unknown test selector: {selector}")
        selected.append("::".join((path.as_posix(), *nodes)))
    return list(dict.fromkeys(selected))


def prepare(
    root: Path, destination: Path, probe: Path | None, selected: list[str] | None = None, *, pipeline: str
) -> Path:
    task = destination / "task"

    def ignore(directory, names):
        excluded = {"evidence", "previews", "__pycache__"}.intersection(names)
        if Path(directory) == root / "task/environment":
            excluded.add("docs")
        if probe is not None and Path(directory).is_relative_to(root / "task/tests"):
            excluded.update(
                name
                for name in names
                if name.endswith(".py")
                and (name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py")
            )
        return excluded

    shutil.copytree(root / "task", task, ignore=ignore)
    if probe is not None:
        source = (root / probe).resolve()
        source.relative_to(root.resolve())
        if source.suffix == ".sh":
            (task / "tests/test_probe.py").write_text(
                "import os, subprocess\nfrom harness import workspace\n\n"
                "def test_shell_probe():\n"
                "    with workspace() as cwd:\n"
                f"        result = subprocess.run(['/usr/sbin/runuser', '-u', 'candidate', '--', 'bash', '-c', {source.read_text()!r}],\n"
                "            stdin=subprocess.DEVNULL, text=True, cwd=cwd,\n"
                "            env={**os.environ, 'PROGRAM': '/app/program'})\n"
                "        assert result.returncode == 0, 'Native shell probe failed; see command output above'\n"
            )
        elif source.suffix == ".py":
            shutil.copyfile(source, task / "tests/test_probe.py")
        else:
            raise ValueError("--probe requires a .sh shell experiment or .py pytest module")
    if not any(
        path.name.startswith("test_") or path.name.endswith("_test.py") for path in (task / "tests").rglob("*.py")
    ):
        raise FileNotFoundError("Write task/tests/test_*.py modules or supply --probe.")
    if probe is None:
        plugin = "_" + pipeline.replace("-", "_") + "_preview"
        shutil.copyfile(root / "tools/preview_report.py", task / f"tests/{plugin}.py")
        arguments = [
            "--rootdir=/tests",
            *(["/tests/" + node for node in selected] if selected is not None else ["/tests"]),
        ]
        (task / "tests/preview_verify.py").write_text(
            f"import sys\nsys.path.insert(0, '/tests')\nfrom verify import main\nmain({arguments!r}, plugins=({plugin!r},))\n"
        )
        launcher = task / "tests/test.sh"
        launcher.write_text(launcher.read_text().replace("/tests/verify.py", "/tests/preview_verify.py"))
    if not (task / "instruction.md").exists():
        (task / "instruction.md").write_text("Native behavioral preview; no solver is invoked.\n")
    docs = task / "environment/docs"
    shutil.copytree(root / "public-docs", docs)
    return task


def run_preview(
    root: Path,
    probe: Path | None = None,
    *,
    pipeline: str,
    tests: list[str] | None = None,
    full: bool = False,
    force: bool = False,
) -> tuple[Path, dict]:
    (root / "previews").mkdir(parents=True, exist_ok=True)
    with (root / "previews/cache.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _run_preview(root, probe, pipeline=pipeline, tests=tests, full=full, force=force)


def _run_preview(
    root: Path, probe: Path | None, *, pipeline: str, tests: list[str] | None, full: bool, force: bool
) -> tuple[Path, dict]:
    root = root.resolve()
    destination = root.resolve() / "previews" / uuid4().hex[:12]
    destination.mkdir(parents=True)
    summary = {
        "status": "infrastructure_error",
        "evidence_directory": str(destination),
        "scope": "native observation only; not qualification",
    }
    try:
        selected = None
        if probe is None:
            before = snapshot(root)
            cache_path = root / "previews/cache.json"
            try:
                cache = json.loads(cache_path.read_text())
                if cache.get("context") != before["context"] or not isinstance(cache.get("tests"), dict):
                    cache = {}
            except (OSError, ValueError, AttributeError):
                cache = {}
            cache.setdefault("tests", {})
            cache["context"] = before["context"]
            valid = {
                node: saved
                for node, saved in cache["tests"].items()
                if isinstance(saved, dict)
                and node in before["tests"]
                and saved.get("fingerprint") == before["tests"][node]
                and passed_receipt(root, saved, node)
            }
            cache["tests"] = valid
            selected = (
                select_tests(root, tests)
                if tests is not None
                else sorted(before["tests"] if force or full else before["tests"].keys() - valid.keys())
            )
            saved_full = cache.get("full", {})
            if not isinstance(saved_full, dict):
                saved_full = {}
            full_hit = (
                not force
                and saved_full.get("fingerprint") == before["fingerprint"]
                and passed_receipt(root, saved_full)
            )
            if full and not full_hit:
                selected = None
            elif full:
                selected = []
            elif tests is not None and not force:
                selected = [node for node in selected if node not in valid]
            summary.update(
                input_fingerprint=before["fingerprint"],
                shared_fingerprint=before["context"],
                test_fingerprints=before["tests"],
                selected_tests=selected,
                reused_tests=sorted(valid),
                cache_hit=selected == [],
            )
            if selected == []:
                if not before["tests"]:
                    raise ValueError("No test cases found")
                summary.update(
                    status="native_pass",
                    coverage_complete=set(valid) == set(before["tests"]),
                    full_suite=bool(full_hit),
                )
                summary.update(observations(root, cache))
                (destination / "preview.json").write_text(json.dumps(summary, indent=2) + "\n")
                return destination, summary
            if selected is not None and tests is None and (not valid or force):
                selected = None
            summary["selected_tests"] = selected
            for node in list(valid):
                if selected is None or any(matches(node, s) or matches(s, node) for s in selected):
                    del valid[node]
            summary["reused_tests"] = sorted(valid)
            cache.pop("full", None)
            save_cache(cache_path, cache)
        task = prepare(root, destination, probe, selected, pipeline=pipeline)
        job = destination / "jobs/native-preview"
        with (destination / "driver.log").open("w") as log:
            run_here(task, job / "trial", log)
        # A copy of the task as it is in task/ now. Only the logs are worth keeping.
        shutil.rmtree(task)
        trials = []
        for path in sorted(job.glob("*/result.json")):
            result = json.loads(path.read_text())
            trials.append(
                {
                    "result": str(path),
                    "reward": (result.get("verifier_result") or {}).get("rewards"),
                    "exception": result.get("exception_info"),
                    "verifier_stdout": str(path.parent / "verifier/test-stdout.txt"),
                }
            )
        summary["trials"] = trials
        if len(trials) == 1 and not trials[0]["exception"]:
            reward = (trials[0]["reward"] or {}).get("reward")
            if isinstance(reward, (int, float)) and 0 <= reward <= 1:
                summary["status"] = "native_pass" if reward == 1 else "native_failure"
        if summary["status"] == "infrastructure_error":
            summary["diagnostic"] = (
                "Preview did not produce one complete native observation; inspect driver.log and trial exceptions. This does not establish seed suitability."
            )
        if probe is None and summary["status"] in {"native_pass", "native_failure"}:
            reports = list(job.glob("*/verifier/preview-cases.json"))
            if len(reports) != 1 or snapshot(root) != before:
                summary.update(
                    status="infrastructure_error",
                    diagnostic="Missing preview case report or inputs changed during execution; results were not cached.",
                )
            else:
                content = reports[0].read_bytes()
                report = json.loads(content)
                saved = {
                    "report": reports[0].relative_to(root).as_posix(),
                    "sha256": hashlib.sha256(content).hexdigest(),
                }
                if not receipt(root, saved):
                    summary.update(
                        status="native_failure",
                        diagnostic="Preview cases include failures, skips, or incomplete execution.",
                    )
                else:
                    for node, fingerprint in before["tests"].items():
                        if (
                            selected is None or any(matches(node, selector) for selector in selected)
                        ) and passed_receipt(root, saved, node):
                            cache["tests"][node] = {**saved, "fingerprint": fingerprint}
                    if selected is None and passed_receipt(root, saved):
                        cache["full"] = {**saved, "fingerprint": before["fingerprint"]}
                    if not passed_receipt(root, saved):
                        summary["status"] = "native_failure"
                    save_cache(cache_path, cache)
                    summary.update(
                        cases=report["cases"],
                        coverage_complete=set(cache["tests"]) == set(before["tests"]),
                        full_suite=selected is None,
                    )
                    summary.update(observations(root, cache))
    except Exception as error:
        summary.update(status="infrastructure_error", error=f"{type(error).__name__}: {error}")
    (destination / "preview.json").write_text(json.dumps(summary, indent=2) + "\n")
    return destination, summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--probe",
        type=Path,
        help="Private .sh experiment ($PROGRAM is native) or .py pytest module relative to the artifact root",
    )
    mode.add_argument(
        "--tests", nargs="+", help="Files or pytest node IDs relative to task/tests; preserve the suite's fixtures"
    )
    mode.add_argument(
        "--full", action="store_true", help="Validate the whole suite together, reusing an identical full result"
    )
    parser.add_argument("--force", action="store_true", help="Bypass cached results")
    args = parser.parse_args()
    # -I excludes the script directory; the pipeline's adapter ships beside this file.
    sys.path.insert(0, str(Path(__file__).parent))
    from runtime_adapter import NAME

    _, summary = run_preview(Path.cwd(), args.probe, pipeline=NAME, tests=args.tests, full=args.full, force=args.force)
    sys.stdout.write(json.dumps(summary, indent=2) + "\n")
    return 0 if summary["status"] == "native_pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
