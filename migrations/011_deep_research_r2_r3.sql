ALTER TABLE asterism.live_run DROP CONSTRAINT IF EXISTS live_run_phase_check;
ALTER TABLE asterism.live_run ADD CONSTRAINT live_run_phase_check
    CHECK (phase IN ('discovery', 'capture', 'extraction', 'verification', 'reassessment'));

ALTER TABLE asterism.live_task DROP CONSTRAINT IF EXISTS live_task_kind_check;
ALTER TABLE asterism.live_task ADD CONSTRAINT live_task_kind_check
    CHECK (kind IN ('discovery', 'capture', 'extraction', 'verification', 'reassessment'));

CREATE TABLE asterism.live_question (
    project_id uuid NOT NULL,
    scope_id uuid NOT NULL,
    id uuid NOT NULL,
    position smallint NOT NULL CHECK (position >= 0),
    prompt text NOT NULL CHECK (char_length(btrim(prompt)) BETWEEN 1 AND 240),
    PRIMARY KEY (project_id, id),
    UNIQUE (project_id, scope_id, position),
    FOREIGN KEY (project_id, scope_id)
        REFERENCES asterism.live_scope (project_id, id)
);

CREATE TABLE asterism.live_preview_usage (
    project_id uuid NOT NULL REFERENCES asterism.live_investigation (project_id),
    id uuid NOT NULL,
    provider text NOT NULL CHECK (btrim(provider) <> ''),
    question text NOT NULL CHECK (btrim(question) <> ''),
    usage jsonb NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    PRIMARY KEY (project_id, id)
);

CREATE TABLE asterism.live_run_policy (
    project_id uuid NOT NULL,
    run_id uuid NOT NULL,
    parent_run_id uuid,
    propose_follow_ups boolean NOT NULL DEFAULT false,
    max_network_requests integer NOT NULL DEFAULT 25
        CHECK (max_network_requests BETWEEN 1 AND 200),
    stop_code text,
    PRIMARY KEY (project_id, run_id),
    FOREIGN KEY (project_id, run_id)
        REFERENCES asterism.live_run (project_id, id),
    FOREIGN KEY (project_id, parent_run_id)
        REFERENCES asterism.live_run (project_id, id)
);

CREATE TABLE asterism.live_follow_up_proposal (
    project_id uuid NOT NULL,
    id uuid NOT NULL,
    run_id uuid NOT NULL,
    question_id uuid NOT NULL,
    source_snapshot_id uuid,
    kind text NOT NULL CHECK (kind IN ('query', 'url', 'registry')),
    target text NOT NULL CHECK (char_length(btrim(target)) BETWEEN 1 AND 2400),
    rationale text NOT NULL CHECK (char_length(btrim(rationale)) BETWEEN 1 AND 4000),
    domains text[] NOT NULL DEFAULT '{}',
    max_calls integer CHECK (max_calls IS NULL OR max_calls > 0),
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    PRIMARY KEY (project_id, id),
    FOREIGN KEY (project_id, run_id)
        REFERENCES asterism.live_run (project_id, id),
    FOREIGN KEY (project_id, question_id)
        REFERENCES asterism.live_question (project_id, id),
    FOREIGN KEY (project_id, source_snapshot_id)
        REFERENCES asterism.source_snapshot (project_id, id)
);

CREATE TABLE asterism.live_follow_up_decision (
    project_id uuid NOT NULL,
    proposal_id uuid NOT NULL,
    sequence bigint NOT NULL,
    decision text NOT NULL CHECK (decision IN ('approve', 'dismiss')),
    child_run_id uuid,
    reason text NOT NULL CHECK (char_length(btrim(reason)) BETWEEN 1 AND 4000),
    recorded_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    PRIMARY KEY (project_id, proposal_id),
    UNIQUE (project_id, child_run_id),
    CHECK ((decision = 'approve') = (child_run_id IS NOT NULL)),
    FOREIGN KEY (project_id, proposal_id)
        REFERENCES asterism.live_follow_up_proposal (project_id, id),
    FOREIGN KEY (project_id, child_run_id)
        REFERENCES asterism.live_run (project_id, id),
    FOREIGN KEY (project_id, sequence)
        REFERENCES asterism.project_event (project_id, sequence)
);

CREATE INDEX ON asterism.live_question (project_id, scope_id, position);
CREATE INDEX ON asterism.live_preview_usage (project_id, recorded_at, id);
CREATE INDEX ON asterism.live_follow_up_proposal (project_id, run_id, created_at);

CREATE TRIGGER immutable_live_question
    BEFORE UPDATE OR DELETE ON asterism.live_question
    FOR EACH ROW EXECUTE FUNCTION asterism.reject_revision_mutation();

CREATE TRIGGER immutable_live_preview_usage
    BEFORE UPDATE OR DELETE ON asterism.live_preview_usage
    FOR EACH ROW EXECUTE FUNCTION asterism.reject_revision_mutation();

CREATE TRIGGER immutable_live_follow_up_proposal
    BEFORE UPDATE OR DELETE ON asterism.live_follow_up_proposal
    FOR EACH ROW EXECUTE FUNCTION asterism.reject_revision_mutation();

CREATE TRIGGER immutable_live_follow_up_decision
    BEFORE UPDATE OR DELETE ON asterism.live_follow_up_decision
    FOR EACH ROW EXECUTE FUNCTION asterism.reject_revision_mutation();
