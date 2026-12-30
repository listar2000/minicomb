# Field notes

Cases from an audit of earlier tasks, judged trial by trial against the instruction and the deployed
state. They are evidence, not rules: each says what happened and why it was fair or unfair.
`knowledge/fair-difficulty.md` names the patterns.

## Fair failures worth copying

- **A queue client, payload deleted early.** Every trial wrote its cleanup record before the
  acknowledgement and then trusted a replayed `DeleteMessage` with the dead worker's receipt, which
  SQS documents as "success, nothing deleted". One solver noted that itself and shipped anyway. The
  requirement lived in the service's documented semantics, and the failure was the solver's.
- **A replication slot ahead of its offset.** A clamp put the slot inside a held transaction, and the
  decoding interface re-emitted it empty after a crash. The trap was in the docs the task shipped;
  the solver never tested against the live database.
- **Blocked, but fair.** A steward called each of these failed designs "permitted" and blocked a
  1/3 or 2/3 round. *A scheduler*: two trials kept a permanent `deleting` row, though the starter's
  `remove()` deletes it and the docs define `deleting` as in progress. *A message bus*: a recovery
  loop re-sent every ready publication with no claim, though the docs allow duplicates only after
  an uncertain send. *An analytics store*: OPERATIONS.md names the lost reply to an applied write; the trial
  handled it for publication but not for the reservation. Each passing trial took the pointed-to path.
- **What made them fair:** the condition was real, documented where an engineer would look, and the
  verifier graded the outcome (data lost or not), not the mechanism.

## Unfair failures, and what was wrong

- **From nowhere.** *A configuration cache*: correct renewal at the 85 500 s standard read from the
  shipped ops table; the verifier changed the standard to 60 000 s halfway through the graded run,
  which nothing visible says. *A lock service*: six of eight failures were an undocumented pin that
  the cache value equals the reply's holder. *A change feed*: every trial failed one hidden rule
  for a recreated slot with no missed row; solvers that judged reading the table disallowed stopped
  for lack of evidence.
- **Removed but still graded.** *A versioned data store*: the instruction's only stated rule allowed serial
  write-then-update; two graded outcomes were marked bad only in incident log lines. *A storage engine*:
  sound per-scan lease pins failed an unstated node-clock rule.
- **One design pinned.** *A job queue*: three trials built a correct claim table and failed the
  same two assertions about the reference's admission table. *A migration tool*: a claim-row lease passed
  every outcome check and failed only "advisory holder in `pg_locks`". *A log forwarder*: end state
  correct, attempt count off by one preseeded resend. *A stream consumer*: a handler that held only offset 1,
  as instructed, failed a test demanding offset 2 too.
- **Undisclosed environment limit.** *The migration tool*: `ON CONFLICT DO UPDATE` died on a SELECT/INSERT-only
  grant and a one-connection pool that nothing visible stated.
- **Contradiction or race.** *A lock test*: logic identical to the reference failed because InnoDB gave
  the row lock to clerk 3 before clerk 2 while the verifier waited on clerk 2. *The change feed*: the
  verifier read a checkpoint the instant a sink file appeared, with no retry, against a 50 ms
  background writer. *A table format*: tests contradicted "the read path stays as it is".
- **Rig artefact.** *The lock service*: a reference-shaped design hung because the verifier's gate held
  every handoff until a nonce it never sent for that path.

## Signatures to notice

- Every trial fails the same assertion the same way, with different designs: suspect the check.
- A failure that cites only a log line or an incident note as the source of the rule: ask whether an
  engineer would treat that line as a requirement.
- A pass-rate drop after a revision that added only tests: probably coverage, possibly unfair.
- A non-monotone sequence (2/3, 2/3, 3/3, 2/3): a revision made the task easier; find what it gave
  away.
