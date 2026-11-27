-- Local authorization is intentionally excluded from the portable research history.
CREATE TABLE asterism.live_restore_approval (
    project_id uuid NOT NULL,
    run_id uuid PRIMARY KEY,
    review_id uuid NOT NULL DEFAULT gen_random_uuid(),
    approved_token text CHECK (approved_token ~ '^[0-9a-f]{64}$'),
    approved_at timestamptz,
    CHECK ((approved_at IS NULL) = (approved_token IS NULL)),
    FOREIGN KEY (project_id, run_id) REFERENCES asterism.live_run (project_id, id)
);

-- Older databases cannot distinguish an imported approval from a local one.
INSERT INTO asterism.live_restore_approval (project_id, run_id)
SELECT project_id, id FROM asterism.live_run WHERE status IN ('queued', 'running');

CREATE VIEW asterism.live_dispatchable_run AS
SELECT r.* FROM asterism.live_run r
WHERE NOT EXISTS (
    SELECT 1 FROM asterism.live_restore_approval a
    WHERE a.run_id = r.id AND a.approved_at IS NULL
);
