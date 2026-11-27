CREATE TABLE asterism.live_identity_decision (
    project_id uuid NOT NULL REFERENCES asterism.live_investigation (project_id),
    sequence bigint NOT NULL,
    id uuid NOT NULL,
    source_entity_id uuid NOT NULL,
    target_entity_id uuid NOT NULL,
    reverses_id uuid,
    reason text NOT NULL CHECK (char_length(btrim(reason)) BETWEEN 1 AND 4000),
    PRIMARY KEY (project_id, sequence),
    UNIQUE (project_id, reverses_id),
    UNIQUE (project_id, id),
    UNIQUE (project_id, id, source_entity_id, target_entity_id),
    CHECK (source_entity_id <> target_entity_id),
    CHECK (reverses_id <> id),
    FOREIGN KEY (project_id, sequence) REFERENCES asterism.project_event (project_id, sequence),
    FOREIGN KEY (project_id, reverses_id, source_entity_id, target_entity_id)
        REFERENCES asterism.live_identity_decision (project_id, id, source_entity_id, target_entity_id)
);

CREATE TRIGGER immutable_live_identity_decision BEFORE UPDATE OR DELETE ON asterism.live_identity_decision
    FOR EACH ROW EXECUTE FUNCTION asterism.reject_revision_mutation();
