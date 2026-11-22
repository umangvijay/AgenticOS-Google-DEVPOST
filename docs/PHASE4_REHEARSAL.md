# Phase 4 §4.7 — migration & backup rehearsal (2026-11-22)

Environment: local compose, storage profile postgres (agentos_test).
Procedure: `pg_dump -Fc agentos_test → /tmp/backup.dump` → `createdb
restore_test` → `pg_restore --no-owner` into the SEPARATE database.

Verified in the restored database (no application code involved):
- run `134e4443-2c04-4cee-8008-b600f6e32bde` — COMPLETED, with its task
  `connector-1` COMPLETED;
- connector revision state `8583e7749c95c760` — verified, operation
  `listData` present in mcp_tools;
- schedule `sched-693295c6738b` — ACTIVE (payload status);
- artifact FILES durable in the compose volume `agentos-artifacts`
  (report.json / report.md readable inside each artifact dir).

Stated limits (§4.7.2): artifacts live on a single-instance compose
volume — they survive container restarts but multi-instance
qualification requires shared durable storage (GCS artifact backend)
plus a cross-instance read-back. NOT tested: a second API instance
reading another instance's artifacts.
