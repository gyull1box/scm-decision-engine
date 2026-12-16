-- Apply once to the database used by the training worker.
CREATE TABLE ops.retrain_job (
    batch text PRIMARY KEY,
    registry text NOT NULL,
    champion text NOT NULL,
    candidate text NOT NULL,
    events text[] NOT NULL,
    result jsonb NOT NULL,
    status text NOT NULL CHECK (status IN ('PREPARED','PROMOTED','RETAINED','REVERTING','ROLLED_BACK')),
    created_at timestamptz NOT NULL DEFAULT now(),
    changed_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON ops.retrain_job(registry,status);
