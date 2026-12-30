# Fixture and observation examples

This is private authoring guidance. Adapt useful examples to the admitted program;
these are neither required scenarios nor an extra acceptance checklist.

## Choose fixtures that exercise a mechanism

Start with upstream tests and their input assets. Record useful source paths in the
current `curation.md`, including how an adapted asset was produced. Respect its license.
Prefer small fixtures whose distinct values expose the operation: two selected objects,
one excluded object, an existing destination and an unrelated sentinel are more useful
than a hundred identical objects. Vary boundaries and interactions when they exercise
different behavior, rather than multiplying examples of the same path.

A fixture generator may write input records, archives or object contents using public
formats and ordinary tools. It must not implement the subject's transformation to
calculate its own expected answer. Do not require private upstream helpers, executables
or source libraries at verification time. For an unfamiliar admitted input format, give
the solver its public format documentation or a small neutral example under `/docs`;
do not hide necessary format knowledge in verifier-only fixtures. Keep test answers and
upstream implementation details private.

## Observe before asserting

Run a shell experiment with `python tools/preview.py --probe experiments/probe.sh`.
The probe executes offline as the candidate in a writable directory. `$PROGRAM` is the
native executable, and AWS endpoint/credentials are already set. For example, after
creating the appropriate input, adapt the command below to the real public syntax:

```bash
set -eu
# Placeholder syntax: replace this invocation with the admitted native command.
set +e
"$PROGRAM" actual-subcommand input.json >stdout.txt 2>stderr.txt
status=$?
set -e
printf 'exit=%s\nstdout:\n' "$status"
cat stdout.txt
printf '\nstderr:\n'
cat stderr.txt
# Inspect the complete resulting files/AWS state independently here.
# After observation, add checks for the native-established result.
```

A nonzero program exit may be the behavior under study; capture it without aborting
before observing effects. Conversely, a probe that only prints output is an experiment,
not a passing behavioral assertion. Read the logs before encoding its results in pytest.
Python/boto3 may create fixtures, inspect state and parse observed outputs; they do not
replace invoking the reference or establish guessed expected behavior.

## Make files accessible to the candidate

The verifier runs as root; `run_program` runs as UID 2000. Use `workspace()` rather than
pytest's root-private `tmp_path`. It makes the top-level directory candidate-owned,
not every descendant your fixture later creates:

```python
import os
from harness import workspace

with workspace() as root:
    incoming = root / "incoming"
    incoming.mkdir(mode=0o755)
    (incoming / "input.json").write_text('{"enabled": true}\n')
    (incoming / "input.json").chmod(0o644)
    output = root / "output"
    output.mkdir(mode=0o755)
    os.chown(output, 2000, 2000)  # Candidate must create files here.
    # run_program([...], cwd=root); inspect results before leaving workspace().
```

If the program must modify an existing file, give it appropriate write permission too.
Do not make all paths world-writable to conceal a mistaken fixture. Keep inputs outside
private verifier paths only when the candidate actually needs them.

## Isolate resources and observe preservation

Use unique, valid AWS resource names per test, fresh candidate configuration when the
program stores local preferences, and fixture teardown with `try/finally`. Delete only
resources the fixture owns, including objects before deleting a nonempty S3 bucket.
Cleanup must run after failed assertions; do not reset all Floci state globally.

For a guarded copy, snapshot relevant source objects and destination files, invoke the
program, then compare the complete relevant maps of names to bytes. Include unrelated
sentinels. Check preservation after **each** refused operation: verifying just the
requested target, or a final state after later operations, can miss collateral damage.
For a successful write/read sequence, independently inspect stored state after writing;
a round trip alone can hide a writer and reader that share the same defect.

## Compare what the public policy actually promises

If native JSON contains `{"enabled": true, "count": 1}`, ordinary decoded equality
can accept `{"enabled": 1, "count": true}`. Keep booleans distinct from numbers.
Under a public **numeric-value** policy, however, `1`, `1.0` and `1e0` are equivalent;
requiring Python `int` rejects permitted output. A small assertion for this shape is:

```python
assert set(observed) == {"enabled", "count"}
assert type(observed["enabled"]) is bool and observed["enabled"] is True
assert type(observed["count"]) in (int, float)  # bool is excluded.
assert observed["count"] == 1
```

Adapt parsing for the actual precision needed, including Decimal when appropriate.
If exact numeric spelling is essential, state that narrower policy publicly and
establish it through native observations. Do not silently impose spelling/type demands
on nested payloads, counts or stored numbers under a value policy.

Self-review both directions: would an incorrect result pass, and would an equivalent
permitted result fail? Run small checks of your assertions with those alternatives;
this validates the comparison policy, not the program's behavior. Expected program
results still come from native bash observations. For an unordered collection, compare
complete members while retaining multiplicity; a dict keyed by identity can silently
collapse duplicate entries. Do not add order requirements the public guide excludes.

Public comparison rules also bound exploration. For ordered records with equal keys,
decide whether tie order matters, is equivalent, or is outside the admitted inputs;
state that policy and align the fixtures/assertions with it. Leave the substantive
ordering rule to discovery without making solvers guess whether incidental tie-breaking
must be reconstructed.

## Split by observable level

For an archive application, `test_cli.py` could cover invocation and serialization,
`test_archives.py` single archive operations, and `test_restore.py` ordered restoration
and failure preservation. For a record application, names such as `test_records.py`
and `test_queries.py` may fit better. Put shared setup in `conftest.py` or a small helper.
Every module exercises the public executable. These names illustrate a useful division;
file counts and this exact layout are not goals.

## Provision an engine once

When the program talks to an engine Floci runs (here RDS Postgres), create the AWS resource
once per session, wait for it, and hand the program its endpoint the way its interface
expects. Fixture setup counts toward the first test's timeout.

```python
import uuid

import boto3
import pytest


@pytest.fixture(scope="session")
def database():
    rds = boto3.client("rds")
    name = "db-" + uuid.uuid4().hex[:8]
    rds.create_db_instance(
        DBInstanceIdentifier=name,
        Engine="postgres",
        DBInstanceClass="db.t3.micro",
        MasterUsername="app",
        MasterUserPassword="app-pass-1",
        AllocatedStorage=20,
    )
    try:
        rds.get_waiter("db_instance_available").wait(
            DBInstanceIdentifier=name, WaiterConfig={"Delay": 2, "MaxAttempts": 150}
        )
        endpoint = rds.describe_db_instances(DBInstanceIdentifier=name)["DBInstances"][0]["Endpoint"]
        yield {"host": endpoint["Address"], "port": endpoint["Port"], "user": "app", "password": "app-pass-1"}
    finally:
        rds.delete_db_instance(DBInstanceIdentifier=name, SkipFinalSnapshot=True)


@pytest.mark.timeout(600)
def test_first_migration(database): ...
```

Give each test its own database, schema, key prefix or topic inside the shared engine.
