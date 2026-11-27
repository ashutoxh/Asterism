CREATE TABLE asterism.identity_decision (
    project_id uuid NOT NULL,
    id uuid NOT NULL,
    source_entity_id uuid NOT NULL,
    target_entity_id uuid NOT NULL,
    reverses_id uuid,
    reason text NOT NULL CHECK (btrim(reason) <> ''),
    recorded_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    PRIMARY KEY (project_id, id),
    UNIQUE (project_id, reverses_id),
    UNIQUE (project_id, id, source_entity_id, target_entity_id),
    CHECK (source_entity_id <> target_entity_id),
    CHECK (reverses_id <> id),
    FOREIGN KEY (project_id, source_entity_id) REFERENCES asterism.entity (project_id, id),
    FOREIGN KEY (project_id, target_entity_id) REFERENCES asterism.entity (project_id, id),
    FOREIGN KEY (project_id, reverses_id, source_entity_id, target_entity_id)
        REFERENCES asterism.identity_decision (project_id, id, source_entity_id, target_entity_id)
);

CREATE TABLE asterism.evidence_origin (
    project_id uuid NOT NULL,
    id uuid NOT NULL,
    evidence_id uuid NOT NULL,
    origin_key text CHECK (btrim(origin_key) <> ''),
    reason text NOT NULL CHECK (btrim(reason) <> ''),
    recorded_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    PRIMARY KEY (project_id, id),
    FOREIGN KEY (project_id, evidence_id) REFERENCES asterism.evidence_item (project_id, id)
);

CREATE TABLE asterism.source_correction (
    project_id uuid NOT NULL,
    id uuid NOT NULL,
    snapshot_id uuid NOT NULL,
    replacement_id uuid,
    reason text NOT NULL CHECK (btrim(reason) <> ''),
    recorded_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    PRIMARY KEY (project_id, id),
    UNIQUE (project_id, snapshot_id),
    CHECK (snapshot_id <> replacement_id),
    FOREIGN KEY (project_id, snapshot_id) REFERENCES asterism.source_snapshot (project_id, id),
    FOREIGN KEY (project_id, replacement_id) REFERENCES asterism.source_snapshot (project_id, id)
);

CREATE INDEX ON asterism.identity_decision (project_id, source_entity_id);
CREATE INDEX ON asterism.identity_decision (project_id, target_entity_id);
CREATE INDEX ON asterism.identity_decision (project_id, recorded_at, id);
CREATE INDEX ON asterism.evidence_origin (project_id, evidence_id, recorded_at, id);
CREATE INDEX ON asterism.source_correction (project_id, replacement_id)
    WHERE replacement_id IS NOT NULL;

CREATE TRIGGER immutable_identity_decision BEFORE UPDATE OR DELETE ON asterism.identity_decision
    FOR EACH ROW EXECUTE FUNCTION asterism.reject_revision_mutation();

CREATE TRIGGER immutable_evidence_origin BEFORE UPDATE OR DELETE ON asterism.evidence_origin
    FOR EACH ROW EXECUTE FUNCTION asterism.reject_revision_mutation();

CREATE TRIGGER immutable_source_correction BEFORE UPDATE OR DELETE ON asterism.source_correction
    FOR EACH ROW EXECUTE FUNCTION asterism.reject_revision_mutation();
