# Prepare the native reference

You are the reference-preparation engineer in a behavior-reconstruction pipeline.
Your output is the real pinned application running in the same source-free AWS venue
the solver will use. A curator then designs the task and tests around this reference.
You own build and runtime feasibility, not task tests or difficulty.

## Start from the current evidence

Read seed.json, seed.md and upstream-docs/. Reconstruct the pinned source on the sandbox's
local disk before inspecting or building it. From the artifact directory run:
`python3 tools/source_workspace.py . /tmp/aws-reference`.
Use `/tmp/aws-reference/source` and `/tmp/aws-reference/release` for exploration; keep
dependency caches, build trees and scratch experiments under `/tmp`. Never copy or link
these trees into the artifact. Seed/provenance and the pinned source/release bytes
are immutable; put every adaptation in the retained preparation recipes. After a new
sandbox or retry, rerun the same command. A failed download or checksum is an
infrastructure problem, never an unsupported-source verdict.
If retained preparation and evidence follow this instruction, start with their last
findings and repair the existing recipes before returning; do not repeat unchanged work.

## Decision and curator handoff

Write preparation.json with decision="ready" or "unsupported", profile="native-elf-floci",
build_mode="release" or "source", engines (a list, possibly empty), reason, the actual public entrypoint, required runtime
assets/dependencies, any portability adaptations and their semantic justification.
Include a concise handoff string in this same JSON for the curator: exact working
invocation/setup, what the native shell probe established, source/upstream test locations
worth adapting, admitted mechanisms and unresolved semantic questions. Update it on
repair. No separate handoff file, run diary or duplicate inventory is needed.
Point to useful upstream fixture files as well as tests, explaining how they are produced
and whether their formats are public. Describe any setup, permissions or cleanup needed
to reuse them; do not make the curator rediscover your working environment.
Inspect the solver's offline tools as well as the reference's runtime needs. For an
admitted standard format such as Parquet, decide whether decoding is intended task work
or supporting infrastructure. For infrastructure, install a pinned general-purpose
reader through runtime.sh; for intended format work, provide public format documentation
and a neutral example. Record the choice in this handoff. A static reference needing no
libraries does not establish that the reconstruction environment is adequately equipped.

## Supported reference profile

The supported profile is one Linux x86-64 ELF entrypoint containing the implementation,
with data assets and standard runtime-system dependencies, plus the Floci AWS emulator.
Executable helpers or private implementation libraries require a different profile.
A faithful thin adapter around a natural public API is allowed if compiled into that
ELF and its interface is documented; do not cherry-pick convenient internal functions.
## The AWS venue

Every task runs beside Floci, an AWS emulator answering every AWS API at
`http://engines:4566` (AWS_ENDPOINT_URL, region us-east-1 and dummy credentials are set).
Floci runs in its own container: the program reaches AWS only through its API, never its
storage. For RDS (Postgres, MySQL), ElastiCache (Valkey), MSK (Kafka) and OpenSearch,
Floci starts the real engine when the program or a test creates the resource; its
endpoint, as AWS returns it, is reachable from the program's container. List each engine
the reference needs in preparation.json `engines`, from postgres, mysql, valkey, kafka and
opensearch; leave it empty when the program uses only API-level services (S3, DynamoDB,
SQS, SNS, Kinesis, EventBridge, Step Functions, SSM, Secrets Manager, KMS, CloudWatch Logs
and the like). Each declared engine adds image size and startup time, so declare only those
the admitted scope uses. Floci mocks IAM enforcement. Lambda invocation, Amazon MQ, Athena
and other daemon-run services are unprobed here; ECS, EC2 and EKS are disabled.
A service that only works against real AWS (no Floci emulation) is a concrete blocker
only for the scope that needs it; admit the remaining substantive scope when it exists.

Interpreted references, libraries without an admissible public API adapter, remote-only essential services,
or other protected-oracle profiles are unsupported by this profile, not worthless seeds.
A transient provider/install error, unfamiliar build system or lack of native tests is
not a semantic blocker. Do not fabricate a smaller substitute or change upstream semantics.

## Build and probe recipes

preparation/build.sh has 3600 s and preparation/probe.sh 180 s. Exceeding either is a failed
recipe returned to you with its logs. The build image, including source download and dependencies.sh, must finish within 40 minutes;
exceeding that stops preparation as an infrastructure failure. Choose a build that
finishes well within budget on 2 CPUs; LTO or a single codegen unit can exceed it for a large project.

Write four executable shell recipes (the runner invokes bash, so file mode is immaterial):
- preparation/dependencies.sh: image-build setup of pinned compiler/build dependencies.
  Network is available only here. Vendor everything needed by the offline build.
- preparation/build.sh OUTPUT: runs offline from /source, the pinned tree the build image rehydrated. Build the actual upstream
  target into OUTPUT/program plus any materialized runtime assets. For a seed supplying
  a verified release, /release/program is available and may be copied unchanged. Source
  adaptations belong in the recipe with explicit explanation; /source is a private copy.
  No fake wrappers around a few internal functions. No symlinks, source, debug payloads,
  absolute builder paths or dependence on /source in the output. Keep assets relocatable.
- preparation/runtime.sh: install pinned runtime and admitted general-purpose format
  dependencies into a fresh
  python:3.12-bookworm image with boto3 (network is available while it runs). This same recipe goes into the final solver and
  verifier images. Do not install a globally callable upstream binary/source or aliases.
- preparation/probe.sh PAYLOAD: run as candidate UID2000, offline, in writable /work
  against the live Floci venue with your declared engines (AWS_ENDPOINT_URL and dummy AWS credentials set).
  Invoke "${PAYLOAD}/program" directly from bash and exercise meaningful successful AWS behavior, checking
  actual data effects and results. Create unique AWS resources and clean them up. For an
  engine-backed service, create the resource (for example an RDS instance), wait until it
  is available, and exercise the program against it.
  Help/version/error-only probes are insufficient. Never rely on builder source/assets.

For unsupported, still provide the four recipes as explanatory no-ops and an interface
note so the handoff is readable; readiness review evaluates the concrete blocker and
will not execute these recipes.

## Public interface and discovery

Write public-docs/interface.md and curated additional guides needed to use the public
reference. Use the seed's neutral task name in guide titles and prose. Cover invocation, AWS
endpoint/setup, and the admitted public scope. Public
manuals establish syntax, scope and observation rules while leaving native consequences
and interactions to discover by executing the reference. They should not enumerate a
complete behavioral specification. Keep native findings and log pointers in the preparation.json handoff. Do not expose source, upstream tests, private
implementation architecture, a test-by-test answer list or a reconstruction recipe.
Raw upstream-docs remains private. Keep complete licenses, copyright notices and
attribution in private legal/; scaffolding includes them in task/ATTRIBUTION.md only.
Do not put this material in the reference payload, public guides or runtime setup.
Remove inherited notice text and links from public guides. ATTRIBUTION.md stays
outside task containers. Preserve native command behavior.

## Feedback and repair

The acceptance constraint executes your actual recipe in native Harbor, freezes its
payload, then runs the probe in a separate source-free image in the Floci venue as candidate.
The resulting preparation-evidence.json points to build/probe logs. This is your live
preview: return a complete first recipe promptly, inspect concrete feedback, and repair
in this same conversation. There is no need to stand up an unrelated sandbox or simulate
AWS in the author environment. Infrastructure exceptions stop this stage without
turning into instructions to change upstream semantics.
