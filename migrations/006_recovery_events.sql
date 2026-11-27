CREATE TABLE asterism.worker_cancellation (
    project_id uuid NOT NULL,
    batch_id uuid NOT NULL,
    reason text NOT NULL CHECK (btrim(reason) <> ''),
    recorded_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    PRIMARY KEY (project_id, batch_id),
    FOREIGN KEY (project_id, batch_id) REFERENCES asterism.worker_batch (project_id, id)
);

CREATE TABLE asterism.project_event (
    project_id uuid NOT NULL REFERENCES asterism.project (id),
    sequence bigint NOT NULL CHECK (sequence > 0),
    type text NOT NULL CHECK (type IN (
        'workspace_changed', 'run_queued', 'run_cancelled',
        'task_leased', 'task_succeeded', 'task_failed', 'task_expired', 'task_cancelled'
    )),
    batch_id uuid,
    recorded_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    PRIMARY KEY (project_id, sequence),
    CHECK (type = 'workspace_changed' OR batch_id IS NOT NULL),
    FOREIGN KEY (project_id, batch_id) REFERENCES asterism.worker_batch (project_id, id)
);

CREATE INDEX ON asterism.project_event (project_id, batch_id) WHERE batch_id IS NOT NULL;

ALTER TABLE asterism.worker_attempt
    DROP CONSTRAINT worker_attempt_status_check,
    DROP CONSTRAINT worker_attempt_check1,
    ADD CONSTRAINT worker_attempt_status_check
        CHECK (status IN ('leased', 'succeeded', 'failed', 'expired', 'cancelled')),
    ADD CONSTRAINT worker_attempt_finished_at_check CHECK (
        (status = 'leased' AND finished_at IS NULL) OR (
            finished_at IS NOT NULL AND (
                (status = 'expired' AND finished_at >= expires_at) OR
                (status IN ('succeeded', 'failed', 'cancelled')
                    AND finished_at >= leased_at AND finished_at < expires_at)
            )
        )
    );

ALTER TABLE asterism.expansion_stop
    DROP CONSTRAINT expansion_stop_reason_check,
    ADD CONSTRAINT expansion_stop_reason_check CHECK (reason IN (
        'depth_limit', 'budget_limit', 'scope_changed', 'scope_violation', 'diminishing_returns',
        'exhausted', 'anchor_unavailable', 'source_unavailable', 'attempts_exhausted', 'cancelled'
    ));

CREATE TRIGGER immutable_worker_cancellation BEFORE UPDATE OR DELETE ON asterism.worker_cancellation
    FOR EACH ROW EXECUTE FUNCTION asterism.reject_revision_mutation();

CREATE TRIGGER immutable_project_event BEFORE UPDATE OR DELETE ON asterism.project_event
    FOR EACH ROW EXECUTE FUNCTION asterism.reject_revision_mutation();

CREATE FUNCTION asterism.append_project_event(
    event_project uuid, event_type text, event_batch uuid
) RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE
    last_sequence bigint;
    last_recorded_at timestamptz;
    next_sequence bigint;
BEGIN
    IF current_setting('asterism.replaying_bundle', true) = 'on' THEN
        RETURN NULL;
    END IF;
    -- Writers hold this lock through commit, so a later cursor cannot become visible first.
    PERFORM 1 FROM asterism.project WHERE id = event_project FOR UPDATE;
    SELECT sequence, recorded_at INTO last_sequence, last_recorded_at
    FROM asterism.project_event WHERE project_id = event_project ORDER BY sequence DESC LIMIT 1;
    next_sequence := coalesce(last_sequence, 0) + 1;
    INSERT INTO asterism.project_event (project_id, sequence, type, batch_id, recorded_at)
    VALUES (event_project, next_sequence, event_type, event_batch,
            greatest(clock_timestamp(), last_recorded_at));
    RETURN next_sequence;
END;
$$;

CREATE FUNCTION asterism.emit_workspace_event() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM asterism.append_project_event(NEW.project_id, 'workspace_changed', NULL);
    RETURN NEW;
END;
$$;

CREATE TRIGGER audit_workspace_event AFTER INSERT ON asterism.audit_event
    FOR EACH ROW WHEN (NEW.event_type IN (
        'finding_published', 'review_recorded', 'source_access_revoked', 'scope_approved'
    )) EXECUTE FUNCTION asterism.emit_workspace_event();

CREATE TRIGGER correction_workspace_event AFTER INSERT ON asterism.source_correction
    FOR EACH ROW EXECUTE FUNCTION asterism.emit_workspace_event();

CREATE TRIGGER identity_workspace_event AFTER INSERT ON asterism.identity_decision
    FOR EACH ROW EXECUTE FUNCTION asterism.emit_workspace_event();

CREATE TRIGGER origin_workspace_event AFTER INSERT ON asterism.evidence_origin
    FOR EACH ROW EXECUTE FUNCTION asterism.emit_workspace_event();

CREATE TRIGGER expansion_stop_workspace_event AFTER INSERT ON asterism.expansion_stop
    FOR EACH ROW EXECUTE FUNCTION asterism.emit_workspace_event();

CREATE FUNCTION asterism.emit_worker_run_event() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_TABLE_NAME = 'worker_batch' THEN
        PERFORM asterism.append_project_event(NEW.project_id, 'run_queued', NEW.id);
    ELSE
        PERFORM asterism.append_project_event(NEW.project_id, 'run_cancelled', NEW.batch_id);
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER queued_run_event AFTER INSERT ON asterism.worker_batch
    FOR EACH ROW EXECUTE FUNCTION asterism.emit_worker_run_event();

CREATE TRIGGER cancelled_run_event AFTER INSERT ON asterism.worker_cancellation
    FOR EACH ROW EXECUTE FUNCTION asterism.emit_worker_run_event();

CREATE FUNCTION asterism.emit_worker_task_event() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' OR NEW.status IS DISTINCT FROM OLD.status THEN
        PERFORM asterism.append_project_event(NEW.project_id, 'task_' || NEW.status, NEW.batch_id);
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER worker_task_event AFTER INSERT OR UPDATE OF status ON asterism.worker_attempt
    FOR EACH ROW EXECUTE FUNCTION asterism.emit_worker_task_event();
