CREATE TABLE asterism.worker_batch (
    project_id uuid NOT NULL,
    id uuid NOT NULL,
    scope_id uuid NOT NULL,
    run_id uuid NOT NULL,
    snapshot_id uuid NOT NULL,
    budget_units smallint NOT NULL CHECK (budget_units >= 0),
    max_workers smallint NOT NULL CHECK (max_workers BETWEEN 1 AND 3),
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    PRIMARY KEY (project_id, id),
    UNIQUE (project_id, run_id),
    FOREIGN KEY (project_id, scope_id, run_id) REFERENCES asterism.run (project_id, scope_id, id),
    FOREIGN KEY (project_id, snapshot_id) REFERENCES asterism.source_snapshot (project_id, id)
);

CREATE TABLE asterism.worker_task (
    project_id uuid NOT NULL,
    batch_id uuid NOT NULL,
    id uuid NOT NULL,
    position integer NOT NULL CHECK (position >= 0),
    input jsonb NOT NULL CHECK (jsonb_typeof(input) = 'object'),
    claim_revision_id uuid,
    PRIMARY KEY (project_id, batch_id, id),
    UNIQUE (project_id, batch_id, position),
    FOREIGN KEY (project_id, batch_id) REFERENCES asterism.worker_batch (project_id, id),
    FOREIGN KEY (project_id, claim_revision_id) REFERENCES asterism.claim_revision (project_id, id)
);

CREATE TABLE asterism.worker_attempt (
    project_id uuid NOT NULL,
    batch_id uuid NOT NULL,
    task_id uuid NOT NULL,
    id uuid NOT NULL,
    attempt_no smallint NOT NULL CHECK (attempt_no BETWEEN 1 AND 3),
    leased_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL CHECK (expires_at > leased_at),
    status text NOT NULL CHECK (status IN ('leased', 'succeeded', 'failed', 'expired')),
    finished_at timestamptz,
    PRIMARY KEY (project_id, batch_id, task_id, id),
    UNIQUE (project_id, batch_id, task_id, attempt_no),
    FOREIGN KEY (project_id, batch_id, task_id)
        REFERENCES asterism.worker_task (project_id, batch_id, id),
    CHECK (
        (status = 'leased' AND finished_at IS NULL) OR (
            finished_at IS NOT NULL AND (
                (status = 'expired' AND finished_at >= expires_at) OR
                (status IN ('succeeded', 'failed') AND finished_at >= leased_at AND finished_at < expires_at)
            )
        )
    )
);

CREATE INDEX ON asterism.worker_batch (project_id, snapshot_id);
CREATE INDEX ON asterism.worker_task (project_id, claim_revision_id) WHERE claim_revision_id IS NOT NULL;
CREATE UNIQUE INDEX ON asterism.worker_attempt (project_id, batch_id, task_id) WHERE status = 'leased';
