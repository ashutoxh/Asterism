CREATE TABLE asterism.saved_investigation (
    project_id uuid PRIMARY KEY REFERENCES asterism.project (id),
    fixture text CHECK (fixture IN ('announcement', 'dense')),
    query text NOT NULL DEFAULT '' CHECK (char_length(query) <= 160),
    deleted_at timestamptz,
    CHECK (fixture IS NOT NULL OR (deleted_at IS NOT NULL AND query = ''))
);

CREATE INDEX ON asterism.project (owner, created_at DESC, id DESC);
