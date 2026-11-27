CREATE TABLE asterism.live_investigation (
    project_id uuid PRIMARY KEY REFERENCES asterism.project (id),
    question text NOT NULL CHECK (btrim(question) <> ''),
    keywords text[] NOT NULL
);

CREATE TABLE asterism.live_scope (
    project_id uuid NOT NULL REFERENCES asterism.live_investigation (project_id),
    id uuid NOT NULL,
    question text NOT NULL,
    keywords text[] NOT NULL,
    scope jsonb NOT NULL,
    roles jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    PRIMARY KEY (project_id, id)
);

CREATE TABLE asterism.live_run (
    project_id uuid NOT NULL,
    id uuid PRIMARY KEY,
    scope_id uuid NOT NULL,
    request_id uuid NOT NULL,
    workers smallint NOT NULL CHECK (workers BETWEEN 1 AND 3),
    max_calls integer CHECK (max_calls > 0),
    status text NOT NULL DEFAULT 'queued' CHECK (
        status IN ('queued', 'running', 'completed', 'partial', 'cancelled')
    ),
    phase text NOT NULL DEFAULT 'discovery' CHECK (
        phase IN ('discovery', 'capture', 'extraction', 'verification')
    ),
    reason text,
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    finished_at timestamptz,
    UNIQUE (project_id, request_id),
    UNIQUE (project_id, id),
    FOREIGN KEY (project_id, scope_id) REFERENCES asterism.live_scope (project_id, id)
);

CREATE TABLE asterism.live_task (
    id uuid PRIMARY KEY,
    project_id uuid NOT NULL,
    run_id uuid NOT NULL,
    kind text NOT NULL CHECK (kind IN ('discovery', 'capture', 'extraction', 'verification')),
    input_key text NOT NULL,
    input jsonb NOT NULL,
    status text NOT NULL DEFAULT 'queued' CHECK (
        status IN ('queued', 'running', 'succeeded', 'failed', 'uncertain', 'cancelled')
    ),
    attempts integer NOT NULL DEFAULT 0,
    lease uuid,
    lease_until timestamptz,
    result jsonb,
    error text,
    UNIQUE (run_id, kind, input_key),
    UNIQUE (project_id, id),
    FOREIGN KEY (project_id, run_id) REFERENCES asterism.live_run (project_id, id),
    CHECK ((lease IS NOT NULL AND lease_until IS NOT NULL) = (status = 'running'))
);

CREATE TABLE asterism.live_attempt (
    project_id uuid NOT NULL,
    task_id uuid NOT NULL,
    lease uuid PRIMARY KEY,
    number integer NOT NULL CHECK (number > 0),
    started_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    finished_at timestamptz,
    status text NOT NULL CHECK (
        status IN ('running', 'succeeded', 'failed', 'expired', 'uncertain', 'cancelled')
    ),
    provider text,
    usage jsonb,
    error text,
    UNIQUE (task_id, number),
    FOREIGN KEY (project_id, task_id) REFERENCES asterism.live_task (project_id, id)
);

CREATE TABLE asterism.live_capture (
    project_id uuid NOT NULL,
    snapshot_id uuid NOT NULL,
    title text NOT NULL,
    content_type text NOT NULL,
    PRIMARY KEY (project_id, snapshot_id),
    FOREIGN KEY (project_id, snapshot_id) REFERENCES asterism.source_snapshot (project_id, id)
);

CREATE TABLE asterism.live_candidate (
    project_id uuid NOT NULL,
    id uuid NOT NULL,
    run_id uuid NOT NULL,
    evidence_id uuid NOT NULL,
    fingerprint text NOT NULL,
    claim jsonb NOT NULL,
    verdict text CHECK (verdict IN ('supported', 'unsupported', 'uncertain_identity', 'out_of_scope')),
    verdict_reason text,
    PRIMARY KEY (project_id, id),
    UNIQUE (run_id, fingerprint),
    FOREIGN KEY (project_id, run_id) REFERENCES asterism.live_run (project_id, id),
    FOREIGN KEY (project_id, evidence_id) REFERENCES asterism.evidence_item (project_id, id)
);

CREATE TABLE asterism.live_review (
    project_id uuid NOT NULL,
    candidate_id uuid NOT NULL,
    sequence bigint NOT NULL,
    decision text NOT NULL CHECK (decision IN ('approve', 'reject')),
    reason text NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    PRIMARY KEY (project_id, candidate_id, sequence),
    FOREIGN KEY (project_id, candidate_id) REFERENCES asterism.live_candidate (project_id, id),
    FOREIGN KEY (project_id, sequence) REFERENCES asterism.project_event (project_id, sequence)
);

CREATE INDEX ON asterism.live_run (project_id, created_at);
CREATE INDEX ON asterism.live_run (created_at) WHERE status IN ('queued', 'running');
CREATE INDEX ON asterism.live_task (run_id, kind, status);
CREATE INDEX ON asterism.live_capture (project_id, snapshot_id);

CREATE TRIGGER immutable_live_scope BEFORE UPDATE OR DELETE ON asterism.live_scope
    FOR EACH ROW EXECUTE FUNCTION asterism.reject_revision_mutation();
CREATE TRIGGER immutable_live_review BEFORE UPDATE OR DELETE ON asterism.live_review
    FOR EACH ROW EXECUTE FUNCTION asterism.reject_revision_mutation();
