-- NULL preserves the older capture-attempt accounting for historical records.
ALTER TABLE asterism.live_attempt ADD COLUMN network_requests integer
    CHECK (network_requests IS NULL OR (provider IS NULL AND network_requests >= 0));

CREATE TABLE asterism.live_candidate_question (
    project_id uuid NOT NULL,
    candidate_id uuid NOT NULL,
    question_id uuid NOT NULL,
    PRIMARY KEY (project_id, candidate_id, question_id),
    FOREIGN KEY (project_id, candidate_id) REFERENCES asterism.live_candidate (project_id, id),
    FOREIGN KEY (project_id, question_id) REFERENCES asterism.live_question (project_id, id)
);
CREATE TRIGGER immutable_live_candidate_question
    BEFORE UPDATE OR DELETE ON asterism.live_candidate_question
    FOR EACH ROW EXECUTE FUNCTION asterism.reject_revision_mutation();

CREATE VIEW asterism.live_available_source AS
SELECT s.*, c.title, c.content_type FROM asterism.source_snapshot s
JOIN asterism.live_capture c ON (c.project_id, c.snapshot_id) = (s.project_id, s.id)
JOIN asterism.source_access a ON (a.project_id, a.snapshot_id) = (s.project_id, s.id)
WHERE a.allowed AND NOT EXISTS (
    SELECT 1 FROM asterism.source_correction x
    WHERE (x.project_id, x.snapshot_id) = (s.project_id, s.id)
);

-- Older reassessments did not record their inputs. All captures in their run
-- may have informed their free-text rationale or stop reason.
CREATE VIEW asterism.live_available_reassessment AS
SELECT t.id, t.project_id, t.run_id FROM asterism.live_task t
WHERE t.kind = 'reassessment' AND t.status = 'succeeded' AND NOT EXISTS (
    SELECT 1 FROM jsonb_array_elements_text(coalesce(t.result->'source_snapshot_ids', (
        SELECT coalesce(jsonb_agg(c.result->>'snapshot_id'), '[]'::jsonb)
        FROM asterism.live_task c
        WHERE c.run_id = t.run_id AND c.kind = 'capture' AND c.result ? 'snapshot_id'
    ))) AS input(id)
    WHERE NOT EXISTS (SELECT 1 FROM asterism.live_available_source s
                      WHERE s.project_id = t.project_id AND s.id::text = input.id)
);

CREATE VIEW asterism.live_available_proposal AS
SELECT p.* FROM asterism.live_follow_up_proposal p
JOIN asterism.live_available_reassessment a
    ON (a.project_id, a.run_id) = (p.project_id, p.run_id)
WHERE p.source_snapshot_id IS NULL OR EXISTS (
    SELECT 1 FROM asterism.live_available_source s
    WHERE (s.project_id, s.id) = (p.project_id, p.source_snapshot_id)
);
