-- Migration 0028 — schedule trigger history on PostgreSQL (Phase 3 §3.1.4).
--
-- SQLite persists every schedule execution (schedule_executions: who ran,
-- which run, what state, when) and sets schedules.last_run_at. The
-- Postgres engine repository had no record_execution at all — run-now
-- crashed with AttributeError and no durable 'last outcome' existed for
-- the run timeline (§3.6) to read.
--
CREATE TABLE IF NOT EXISTS pg_schedule_executions (
    schedule_id text        NOT NULL,
    run_id      text        NOT NULL,
    status      text        NOT NULL,
    triggered_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (schedule_id, run_id)
);
CREATE INDEX IF NOT EXISTS idx_pg_schedule_executions_schedule
    ON pg_schedule_executions (schedule_id, triggered_at DESC);
