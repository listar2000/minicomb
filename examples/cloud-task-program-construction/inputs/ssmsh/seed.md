Reconstruct the observable behaviour of ssmsh: shell and batch client for SSM Parameter Store (cd/ls/get/put/cp/mv/rm/history).

Surface in scope: Batch mode `ssmsh -file cmds.txt` (or stdin) with `-output text|json|value` and `-dry-run`: `cd`, `ls` (-r), `get` (incl. name:version selectors), `put` (key=value forms: name, value, type, description, key, overwrite, tier), `cp` and `mv` (recursive, preserving type/key/description), `rm` (-r), `history`, `decrypt` and `key` toggles, relative paths and `..`. Out of scope: interactive readline/completion, parameter policies (Advanced tier), multi-profile switching, multi-region copies.

AWS services (Floci): ssm, kms. Engines: none.
Endpoint configuration: AWS_ENDPOINT_URL / AWS_ENDPOINT_URL_SSM via aws-sdk-go-v2 LoadDefaultConfig; region via -region config or AWS_REGION

Graded state: Parameters via boto3 after a batch (names, values, Type, KeyId, Description, versions), so cp/mv/rm effects are checked in SSM; stdout in json/value output modes for ls/get/history; exit status of failing commands (e.g. put without overwrite on an existing name).

Reconstruction value: Path resolution against a cwd (relative, `..`, trailing slashes, root), recursive copy that maps a subtree to a new prefix while keeping each parameter's type and KMS key, move as copy-then-delete with partial-failure behaviour, put argument grammar, version selectors, batching of DeleteParameters (10 per call), dry-run plans, output-mode formats.

Build route: go build . (modules)

Risks: Interactive shell must be bypassed (use -file); default ~/.ssmshrc read. Policies/Advanced tier likely unsupported by Floci, keep out. Text output formatting should not be the main signal.
