Reconstruct the observable behaviour of cli53: Route 53 zones and records from BIND zone files (import/export/rrcreate/rrdelete).

Surface in scope: `cli53 create/delete [--purge]/list`, `import --file zone.txt [--replace|--upsert] [--dry-run] [--editauth]`,
`export [--full]`, `rrcreate [--replace]`, `rrdelete`, `rrpurge --confirm`, `validate --file`. Record types
A/AAAA/CNAME/MX/TXT/SRV/NS/PTR plus Route 53 extensions in comments (AWS alias, weighted/failover/
geolocation routing with identifiers). Out of scope: `instances` (needs EC2), private zones/VPC, health
checks, delegation sets.

AWS services (Floci): route53. Engines: none.
Endpoint configuration: global flag `--endpoint-url http://localhost:4566` (main.go:42; util.go:275 BaseEndpoint); AWS_REGION must be set when it is used (util.go:78).

Graded state: boto3 route53 list_hosted_zones / list_resource_record_sets: exact record sets (name, type, TTL, values,
SetIdentifier/Weight, AliasTarget) after import/replace/upsert/rrcreate/rrdelete; SOA/NS untouched unless
--editauth; `export` stdout parsed as a zone file and compared as a set; dry-run makes no change.

Reconstruction value: BIND zone-file parsing (origin, $TTL, relative names, multi-string TXT, escaping) and the cli53
comment extensions, grouping RRs into RRsets, diffing desired vs existing for --replace (deletes+creates)
vs --upsert, batching changes under the 1000-change/32000-char limits, SOA/NS handling, export formatting
with absolute/relative names.

Build route: go build ./cmd/cli53 (Go modules, aws-sdk-go-v2)

Risks: Route 53 on Floci is unprobed (routing policy fields, alias targets, change batching). Keep zones public
and records simple-to-moderate.

Unprobed Floci services: route53 (verify before relying on them).
