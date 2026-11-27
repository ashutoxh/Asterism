CREATE TABLE asterism.expansion_plan (
    project_id uuid NOT NULL,
    id uuid NOT NULL,
    scope_id uuid NOT NULL,
    anchor_claim_id uuid NOT NULL,
    subject_id uuid NOT NULL,
    work_id uuid NOT NULL,
    max_depth smallint NOT NULL CHECK (max_depth BETWEEN 0 AND 3),
    budget_units smallint NOT NULL CHECK (budget_units >= 0),
    max_workers smallint NOT NULL CHECK (max_workers BETWEEN 1 AND 3),
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    PRIMARY KEY (project_id, id),
    UNIQUE (project_id, scope_id, id),
    FOREIGN KEY (project_id, scope_id) REFERENCES asterism.scope (project_id, id),
    FOREIGN KEY (project_id, anchor_claim_id) REFERENCES asterism.publication (project_id, claim_revision_id),
    FOREIGN KEY (project_id, subject_id) REFERENCES asterism.entity (project_id, id),
    FOREIGN KEY (project_id, work_id) REFERENCES asterism.entity (project_id, id)
);

CREATE TABLE asterism.expansion_follow_up (
    project_id uuid NOT NULL,
    id uuid NOT NULL,
    plan_id uuid NOT NULL,
    scope_id uuid NOT NULL,
    parent_id uuid,
    question_id uuid NOT NULL,
    depth smallint NOT NULL CHECK (depth BETWEEN 1 AND 3),
    branch_key text NOT NULL CHECK (branch_key IN ('receipts', 'target', 'corroboration')),
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    approved_at timestamptz,
    batch_id uuid,
    completed_at timestamptz,
    new_findings integer CHECK (new_findings >= 0),
    PRIMARY KEY (project_id, id),
    UNIQUE (project_id, plan_id, id),
    UNIQUE (project_id, plan_id, depth),
    UNIQUE (project_id, batch_id),
    CHECK ((depth = 1) = (parent_id IS NULL) AND parent_id <> id),
    CHECK (approved_at >= created_at),
    CHECK (batch_id IS NULL OR approved_at IS NOT NULL),
    CHECK (completed_at IS NULL OR (batch_id IS NOT NULL AND completed_at >= approved_at)),
    CHECK ((completed_at IS NULL) = (new_findings IS NULL)),
    FOREIGN KEY (project_id, scope_id, plan_id) REFERENCES asterism.expansion_plan (project_id, scope_id, id),
    FOREIGN KEY (project_id, scope_id, question_id) REFERENCES asterism.question (project_id, scope_id, id),
    FOREIGN KEY (project_id, plan_id, parent_id) REFERENCES asterism.expansion_follow_up (project_id, plan_id, id),
    FOREIGN KEY (project_id, batch_id) REFERENCES asterism.worker_batch (project_id, id)
);

CREATE TABLE asterism.expansion_stop (
    project_id uuid NOT NULL,
    id uuid NOT NULL,
    plan_id uuid NOT NULL,
    follow_up_id uuid,
    reason text NOT NULL CHECK (reason IN (
        'depth_limit', 'budget_limit', 'scope_changed', 'scope_violation', 'diminishing_returns',
        'exhausted', 'anchor_unavailable', 'source_unavailable', 'attempts_exhausted'
    )),
    details text NOT NULL CHECK (btrim(details) <> ''),
    recorded_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    PRIMARY KEY (project_id, id),
    UNIQUE (project_id, plan_id),
    FOREIGN KEY (project_id, plan_id) REFERENCES asterism.expansion_plan (project_id, id),
    FOREIGN KEY (project_id, plan_id, follow_up_id) REFERENCES asterism.expansion_follow_up (project_id, plan_id, id)
);

CREATE INDEX ON asterism.expansion_plan (project_id, anchor_claim_id);
CREATE INDEX ON asterism.expansion_plan (project_id, subject_id);
CREATE INDEX ON asterism.expansion_plan (project_id, work_id);
CREATE INDEX ON asterism.expansion_follow_up (project_id, scope_id, plan_id);
CREATE INDEX ON asterism.expansion_follow_up (project_id, scope_id, question_id);
CREATE INDEX ON asterism.expansion_follow_up (project_id, plan_id, parent_id) WHERE parent_id IS NOT NULL;

CREATE TRIGGER immutable_expansion_plan BEFORE UPDATE OR DELETE ON asterism.expansion_plan
    FOR EACH ROW EXECUTE FUNCTION asterism.reject_revision_mutation();

CREATE TRIGGER immutable_expansion_stop BEFORE UPDATE OR DELETE ON asterism.expansion_stop
    FOR EACH ROW EXECUTE FUNCTION asterism.reject_revision_mutation();

CREATE TRIGGER preserve_expansion_follow_up BEFORE DELETE ON asterism.expansion_follow_up
    FOR EACH ROW EXECUTE FUNCTION asterism.reject_revision_mutation();

CREATE FUNCTION asterism.preserve_expansion_follow_up_state() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF (OLD.project_id, OLD.id, OLD.plan_id, OLD.scope_id, OLD.parent_id, OLD.question_id,
        OLD.depth, OLD.branch_key, OLD.created_at)
        IS DISTINCT FROM
       (NEW.project_id, NEW.id, NEW.plan_id, NEW.scope_id, NEW.parent_id, NEW.question_id,
        NEW.depth, NEW.branch_key, NEW.created_at)
       OR (OLD.approved_at IS NOT NULL AND NEW.approved_at IS DISTINCT FROM OLD.approved_at)
       OR (OLD.batch_id IS NOT NULL AND NEW.batch_id IS DISTINCT FROM OLD.batch_id)
       OR (OLD.completed_at IS NOT NULL AND (NEW.completed_at, NEW.new_findings)
           IS DISTINCT FROM (OLD.completed_at, OLD.new_findings)) THEN
        RAISE EXCEPTION 'Recorded expansion follow-up state cannot be revised'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER forward_only_expansion_follow_up BEFORE UPDATE ON asterism.expansion_follow_up
    FOR EACH ROW EXECUTE FUNCTION asterism.preserve_expansion_follow_up_state();
