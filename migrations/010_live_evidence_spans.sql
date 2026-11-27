CREATE TABLE asterism.live_candidate_span (
    project_id uuid NOT NULL,
    candidate_id uuid NOT NULL,
    position smallint NOT NULL CHECK (position >= 0),
    evidence_id uuid NOT NULL,
    role text NOT NULL CHECK (
        role IN ('primary', 'entity', 'period', 'units', 'qualification')
    ),
    PRIMARY KEY (project_id, candidate_id, position),
    UNIQUE (project_id, evidence_id),
    FOREIGN KEY (project_id, candidate_id)
        REFERENCES asterism.live_candidate (project_id, id),
    FOREIGN KEY (project_id, evidence_id)
        REFERENCES asterism.evidence_item (project_id, id)
);

CREATE INDEX ON asterism.live_candidate_span (project_id, evidence_id);

CREATE TRIGGER immutable_live_candidate_span
    BEFORE UPDATE OR DELETE ON asterism.live_candidate_span
    FOR EACH ROW EXECUTE FUNCTION asterism.reject_revision_mutation();
