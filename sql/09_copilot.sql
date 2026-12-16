-- Apply after 08_approval.sql, then run python -m src.agent.workflow --setup.
BEGIN;
CREATE TABLE ops.copilot_case (
  thread_id uuid PRIMARY KEY,
  run_id bigint NOT NULL REFERENCES mart.daily,
  actor text NOT NULL,
  request_body jsonb NOT NULL,
  proposal_id bigint UNIQUE REFERENCES ops.proposal,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX ON ops.copilot_case(run_id);
COMMIT;
