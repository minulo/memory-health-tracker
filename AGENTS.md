# Using StorageLens from an agent

StorageLens is read-only. An agent can run every command here without risk of
changing the disk. Deleting is a human step: the agent may generate a cleanup
script and explain it, but the person runs it.

## Loop

1. `python3 -m storagelens scan ~ -o report.json --health --log-window 24h`
   Exit code: 0 healthy, 1 warnings, 2 failures, 3 bad input report.
2. Read `report.json` (schema `storagelens.report/1`, see `python3 -m storagelens schema`).
   Start with `summary`, `metrics`, `health.overall`, then `recommendations`.
3. To explain where space went, walk `tree` from the root by `bytes`. Nodes
   with `rule` are cleanup candidates; `kind: "aggregate"` folds small items.
4. To propose cleanup: pick recommendation `id`s, then
   `python3 -m storagelens cleanup report.json --ids npm-cache,xcode-deriveddata -o cleanup.sh`
   and show the person the script. Prefer ids with `safety: "safe"`.
5. To track change over time: keep dated reports and run
   `python3 -m storagelens diff old.json new.json` (schema `storagelens.diff/1`).

## Key fields

| Field | Meaning |
| --- | --- |
| `summary.free_bytes` | Free space on the volume now |
| `summary.safe_bytes` | Sum of `safe` recommendations |
| `summary.review_bytes` | Sum of `review` recommendations |
| `summary.not_scanned_bytes` | Volume used minus scanned: system, apps, other volumes, snapshots, purgeable |
| `scan.unreadable` | Paths the scan could not read (often privacy-protected folders) |
| `recommendations[].tool_command` | The owning tool's own clean command, when one exists |
| `health.checks[].status` | `ok`, `info`, `warn`, `fail`, `skipped`, `error` |
| `health.checks[].evidence` | The raw facts behind the status; quote these, not the summary |
| `health.checks[].interpretation_confidence` | `inferred` means the mapping from output to status is StorageLens's reading, not Apple's documented meaning |
| `health.manual_checks` | Heavier or state-changing steps to suggest to the person, never to run unasked |

## Interpreting health

* `system_seal`: trust *Snapshot Sealed*. A System volume showing
  `Sealed: Broken` while its booted snapshot shows `Snapshot Sealed: Yes` is a
  pattern seen on healthy Macs.
* `fsck_history`: lines saying a container "is mounted with write access;
  please re-run with -l" mean the check did not run, not that damage was found.
* `log_errors`: kernel `I/O error` events are treated as a failure; APFS
  errors alone are a warning, because APFS logs some errors during normal work.

## Local API (`python3 -m storagelens serve`, 127.0.0.1:8765)

| Method | Path | Returns |
| --- | --- | --- |
| GET | `/api/report` | full report |
| GET | `/api/summary` | summary + metrics |
| GET | `/api/recommendations` | recommendations |
| GET | `/api/health` | health section |
| GET | `/api/node?path=/Users/me/Library` | one subtree |
| GET | `/api/status` | scan progress |
| POST | `/api/scan` `{"root":"~","health":true}` | starts a rescan (202) |
| POST | `/api/cleanup-script` `{"ids":[...]}` | bash script, text/plain |
| GET | `/metrics` | Prometheus text |
| GET | `/api/schema` | JSON Schema |

POST requests carrying a non-local `Origin` header are refused, so a web page
cannot trigger scans.
