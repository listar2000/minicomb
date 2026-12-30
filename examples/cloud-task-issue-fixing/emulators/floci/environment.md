# The venue a task runs in

Every task built here runs as a Harbor task in **one sandbox container** with **Floci 2.2.0**
inside it, run as one native binary. Nothing else is reachable at solve time: no second container,
no Docker socket, no managed AWS account. The solver's code runs as ordinary local processes;
anything that must survive a process death, be observed by the verifier, or be contended for by
two writers lives in one of the emulated services.

> **Compute is local processes. Durable state is the services.**

The verifier starts each role (writer, recoverer, rival) as its own process in its own fresh working
directory, with `PYTHONPATH=/app` and no shared temporary directory. A local file is therefore never
a coordination channel between roles: a solution that parks its intent, its lock, or its pending
state on local disk cannot be read by the process that has to finish the job. Say so in the
instruction, and the local-file shortcut fails on its own.

## Layout

```text
task/
  instruction.md                 # the incident brief the solver reads
  task.toml                      # Harbor metadata, budgets, resources, healthcheck
  environment/
    Dockerfile                   # the pinned image; the starter and every public artefact
    start_floci.sh               # boots the emulator and waits for it
    app/                         # everything that becomes /app: starter code, schemas,
      ...                        # contracts, seed scripts, immutable evidence
  solution/
    solve.sh                     # the reference: installs the reference implementation into /app
    ...                          # the reference implementation itself
  tests/
    test.sh                      # boots the emulator, runs the verifier, writes the reward
    test_*.py                    # the independent verifier
notes/
  DIFFICULTY.md                  # the private design note, written before task/
  journal.md                     # the first entry, then one per revision
  shortcut/
    solve.sh                     # a complete solution/ installing the least-work patch
    ...
```

`solution/` is never part of the image build context: it is mounted at `/solution` only when the
verifier runs, so nothing under `environment/` may copy or reference it.

## Runtime paths

| Authored path | Runtime path | Role |
|---|---|---|
| `environment/app/` | `/app` | the solver's working state, graded by the tests |
| `solution/` | `/solution` | reference implementation, oracle only |
| `tests/` | `/tests` | hidden verifier |
| reward | `/logs/verifier/reward.txt` | `1` on success, `0` on failure, always written |

## The pinned lifecycle

```dockerfile
# The native Floci binary on a plain Python image; the image digest is the one the oracle has proven.
FROM floci/floci:2.2.0@sha256:e97cd0c1dc2aa14e7697fb5ef5018404c4d6345169dbd276315f0bed2c7b0520 AS floci

FROM python:3.11.12-slim-bookworm@sha256:dbf1de478a55d6763afaa39c2f3d7b54b25230614980276de5cacdde79529d0c
ENV FLOCI_SERVICES_ECS_ENABLED=false
ENV AWS_ENDPOINT_URL=http://localhost:4566 AWS_DEFAULT_REGION=us-east-1 AWS_ACCESS_KEY_ID=test AWS_SECRET_ACCESS_KEY=test
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl procps git zip unzip \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir --break-system-packages boto3==1.35.99 pytest==8.3.4 awscli==1.36.40 awscli-local==0.22.2
COPY --from=floci /app/application /opt/floci/floci
ENV FLOCI_VERSION=2.2.0 FLOCI_STORAGE_PERSISTENT_PATH=/opt/floci/data
RUN mkdir -p /opt/floci/data && chmod -R 777 /opt/floci/data
WORKDIR /app
COPY app/ /app/
COPY start_floci.sh /usr/local/bin/start_floci.sh
RUN chmod +x /usr/local/bin/start_floci.sh
```

`FLOCI_SERVICES_ECS_ENABLED=false` is not optional: with ECS on, Floci spends about 15 s at boot
looking for a Docker daemon the sandbox does not have. The binary lives outside `/app`, so
`COPY app/ /app/` never collides with it.

```bash
#!/usr/bin/env bash
# environment/start_floci.sh: idempotent boot, then wait for health.
set -euo pipefail
if ! pgrep -x floci >/dev/null 2>&1; then
  nohup /opt/floci/floci >/tmp/floci.log 2>&1 </dev/null &
fi
for _ in $(seq 1 120); do
  if curl -fsS http://localhost:4566/_floci/health >/dev/null 2>&1; then exit 0; fi
  sleep 1
done
tail -200 /tmp/floci.log >&2 || true
exit 1
```

```bash
#!/usr/bin/env bash
# tests/test.sh: the verifier owns the reward file and never leaves it unwritten.
set -uo pipefail
mkdir -p /logs/verifier
bash /usr/local/bin/start_floci.sh || { echo 0 > /logs/verifier/reward.txt; exit 1; }
python3 -m pytest -q -p no:cacheprovider /tests/test_*.py > /logs/verifier/tests.txt 2>&1
rc=$?
cat /logs/verifier/tests.txt
if [ "$rc" -eq 0 ]; then echo 1 > /logs/verifier/reward.txt; else echo 0 > /logs/verifier/reward.txt; fi
exit "$rc"
```

```bash
#!/usr/bin/env bash
# solution/solve.sh: install the reference into /app; resolve files relative to this script.
set -euo pipefail
cp "$(dirname "$0")/reference.py" /app/worker.py
```

Pin everything: the image tag, every Python package, every service version the task depends on.
Heredocs in the Dockerfile are not portable across the supported builders; copy files instead.

## Inducing a schedule

Almost every task here is graded on what happens when a process is interrupted at one exact point:
between the check and the write, between the write and the record, after the record and before the
acknowledgement. The verifier cannot hit that point by sleeping. It needs a **seam**: a named pause
the process announces and waits at, so the verifier can act while it is stopped, then release or
kill it.

The seam lives in the starter under `environment/app/`, under a neutral, position-based name: it may
say where in the flow it pauses, never which condition it exercises. Do not enumerate the seams
anywhere solver-visible; the instruction says only that any reimplementation must keep announcing
the pauses the starter announces. A solver that removes the seams has broken the contract, and the
verifier sees that as a failure rather than as a passing run.

One shape that works, with no dependency beyond the standard library:

```python
# environment/app/seam.py: announce a named point and block until the driver releases it.
import json, os, socket


def seam(name, **facts):
    path = os.environ.get("SEAM_SOCKET")
    if not path:
        return  # unset in normal operation: no pause
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.connect(path)
        client.sendall((json.dumps({"seam": name, **facts}) + "\n").encode())
        client.recv(64)  # the driver's ack; a kill never sends one
```

```python
# tests/: drive it. Accept the announcement, act while the writer is stopped, then release or kill.
listener.settimeout(60)
writer = subprocess.Popen(
    ["python3", "/app/writer.py"], cwd=tempfile.mkdtemp(), env={**os.environ, "SEAM_SOCKET": path, "PYTHONPATH": "/app"}
)
connection, _ = listener.accept()
announced = json.loads(connection.recv(4096))  # {"seam": "before_commit", "generation": 7}
steal_the_lease()  # the rival takes over here
writer.kill()  # or connection.sendall(b"go") to let it finish
```

Three rules make the seam grade the coupling rather than the solver's luck:

- **Put it between the decision and the durable effect.** A seam before the admission check only
  tests that the check exists. A seam after the check and before the write is what separates
  check-then-write from a write that is itself conditional on what was checked.
- **Make the announcement carry the facts you will grade** — the generation, the digest, the owner
  it believes it holds — so the verifier asserts on what the process decided, not on what it wrote.
- **Assume the solver re-checks after the seam.** A correct solution may legitimately re-read at the
  moment of the write; if that makes the shortcut safe, the seam is in the wrong place or the
  obligation needs a second writer that wins the race. Fix the schedule, do not narrow the timing.

Seams are also how the verifier observes safety *during* execution rather than only at the end.

## `task.toml`

```toml
schema_version = "1.4"
artifacts = ["/app"]                  # the solver's final tree, exported for the pipeline to read

[task]
name = "cloud-tasks/<task-slug>"
description = "<one line>"

[metadata]
task_type = "issue_fixing"
category = "aws-floci"
tags = ["aws", "<service>", "<mechanism>"]
difficulty_explanation = "<the coupled obligations and the schedule that exposes them>"
expert_time_estimate_hours = 4.0

[verifier]
timeout_sec = 600.0                   # what the whole verifier needs, with headroom

[agent]
timeout_sec = 3600.0                  # the solver budget named in brief.md

[environment]
network_mode = "public"
build_timeout_sec = 600.0
cpus = 2
memory_mb = 3072
storage_mb = 12288

[environment.healthcheck]
command = "bash /usr/local/bin/start_floci.sh"
interval_sec = 5.0
timeout_sec = 500.0
start_period_sec = 15.0
start_interval_sec = 5.0
retries = 4
```

The healthcheck boots the emulator before the solver's first command, so the solver starts with a
healthy endpoint; `tests/test.sh` boots it again idempotently because the verifier may run in a
fresh container. Keep `cpus`, `memory_mb`, and `storage_mb` at these values unless the task needs
more; they are what the venue supports.

## Endpoint semantics

All services answer on `http://localhost:4566` in `us-east-1` with the fixed local credentials
`test`/`test`. Region and account are fixed, so cross-region and cross-account behaviour does not
port. Everything is in-process and single-node, so latencies are small; a mechanism whose only
difficulty is "the real service is slow" does not port either. What ports is *semantics*: a
conditional write really is rejected, a visibility timeout really expires, a transaction really is
atomic, a shard really orders its records.

Available with a real data plane: S3 (buckets, objects, metadata, listing, concurrent access,
`If-Match` conditional puts, versioning and exact-version deletes, Object Lock retention, multipart
uploads), DynamoDB (tables, items, conditional writes that can return the current item,
transactions with `ClientRequestToken` idempotency, consistent reads, query and scan, Streams in
commit order), SQS (standard and FIFO queues, visibility, redrive, attributes), Kinesis (streams,
shard iterators, shard split and merge with parent lineage), SNS (topics, SQS delivery),
EventBridge (buses and rules) and EventBridge Scheduler one-time schedules into SQS, Step Functions
(Standard executions, with an IAM role, and `waitForTaskToken` pauses), SSM Parameter Store,
Secrets Manager with rotation staging labels, KMS (encryption context, data keys, `ReEncrypt`,
disabled keys), Glue Data Catalog tables with `VersionId` checks, CloudWatch Logs, CloudFormation for supported
resources, IAM and STS control plane. API Gateway answers as a control plane only. AppConfig
deployments read through AppConfigData, Firehose into S3, Route 53, ELB v2 and Cognito user pools
are documented but unprobed: candidates, not promises.

These are where a mechanism can keep its own primitive instead of being moved onto DynamoDB: an S3
lease fenced by `If-Match`, a commit guarded by a Glue `VersionId`, a rotation that moves
`AWSPENDING` to `AWSCURRENT`, a consumer that follows a split shard. Prefer the source's own primitive when the package maps it.

Floci gets three things wrong, and a task that touches them must be built around them:

- **A rejected conditional S3 put poisons its connection.** After a `412 PreconditionFailed` on a
  `PutObject` with `If-Match`, the next request on the same keep-alive connection gets a spurious
  400 or 405. The starter, the reference and the verifier must not read it as a verdict: give each
  contender its own `boto3` client and replace it after a 412, so the next S3 call opens a new
  connection and a lost race is a 412 and nothing else.
- **`If-None-Match: *` and `CopySourceIfMatch` are broken.** A create-only put answers and then
  breaks the next request the same way, and a guarded `CopyObject` is a 400. Make `If-Match` on an
  existing object, or a DynamoDB conditional write, the arbiter.
- **A second `SendTaskSuccess` on one task token is accepted**, where AWS rejects it. A verifier
  cannot grade a duplicate completion by the emulator's rejection; grade what the workflow did.

**Mocked only:** IAM policy *enforcement*. Roles and policies are stored and returned, then every
data-plane call succeeds anyway; a task whose hard part is "the wrong principal must be denied" has
no verifier here.

**Blocked in this venue:** everything Floci runs as a real engine on a Docker daemon — Lambda
invocation and event source mappings, RDS, ElastiCache, MSK, OpenSearch, Amazon MQ, EC2, ECS, EKS,
MWAA, Athena, CodeBuild, ECR — because the task sandbox gives Floci no daemon. Batch is control
plane only. Port such a mechanism onto a local process or an API service above, or say in
`notes/DIFFICULTY.md` that it does not port.

The source package's capability ids are candidates, not promises, so check the ones the task depends
on before you build on them.

## What you can run while authoring

Your own sandbox is not the pinned image. There is no Docker, no Floci and no `/app`; you have
the network, `pip`, `curl` and `git`, and nothing else is guaranteed. Useful checks that do fit:

- `python3 -m py_compile` over everything you write, and a `tomllib` parse of `task/task.toml`.
- `pip install boto3==1.35.99 pytest==8.3.4` — the Dockerfile's own pins — plus `moto` to exercise
  the protocol logic of the starter, the reference and the verifier against a stub of the service.
- Reading the retained source under `package/data/` for the exact semantics you are porting.

A `moto` result is not a Floci capability guarantee: the two disagree, most often on
conditional-expression and transaction detail, and `moto` has none of Floci's bugs above. Do not
spend the session reproducing the emulator to settle it. The `oracle` check runs the real image on the real emulator and is the
authority; record in `notes/DIFFICULTY.md` exactly what you ran and what it does not cover.
