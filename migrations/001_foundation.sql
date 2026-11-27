CREATE SCHEMA IF NOT EXISTS asterism;

CREATE TABLE asterism.project (
    id uuid PRIMARY KEY,
    owner text NOT NULL CHECK (btrim(owner) <> ''),
    title text NOT NULL CHECK (btrim(title) <> ''),
    created_at timestamptz NOT NULL DEFAULT transaction_timestamp()
);

CREATE TABLE asterism.scope (
    project_id uuid NOT NULL REFERENCES asterism.project (id),
    id uuid NOT NULL,
    version integer NOT NULL CHECK (version > 0),
    approved_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    PRIMARY KEY (project_id, id),
    UNIQUE (project_id, version)
);

CREATE TABLE asterism.question (
    project_id uuid NOT NULL,
    id uuid NOT NULL,
    scope_id uuid NOT NULL,
    prompt text NOT NULL CHECK (btrim(prompt) <> ''),
    PRIMARY KEY (project_id, id),
    UNIQUE (project_id, scope_id, id),
    FOREIGN KEY (project_id, scope_id) REFERENCES asterism.scope (project_id, id)
);

CREATE TABLE asterism.run (
    project_id uuid NOT NULL,
    id uuid NOT NULL,
    scope_id uuid NOT NULL,
    question_id uuid NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    PRIMARY KEY (project_id, id),
    UNIQUE (project_id, scope_id, id),
    FOREIGN KEY (project_id, scope_id, question_id)
        REFERENCES asterism.question (project_id, scope_id, id)
);

CREATE TABLE asterism.entity (
    project_id uuid NOT NULL REFERENCES asterism.project (id),
    id uuid NOT NULL,
    kind text NOT NULL CHECK (kind IN ('organization', 'work')),
    name text NOT NULL CHECK (btrim(name) <> ''),
    PRIMARY KEY (project_id, id),
    UNIQUE (project_id, kind, name)
);

CREATE TABLE asterism.source_snapshot (
    project_id uuid NOT NULL REFERENCES asterism.project (id),
    id uuid NOT NULL,
    locator text NOT NULL CHECK (btrim(locator) <> ''),
    sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    source_published_on date,
    captured_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    PRIMARY KEY (project_id, id)
);

CREATE TABLE asterism.source_access (
    project_id uuid NOT NULL,
    snapshot_id uuid NOT NULL,
    allowed boolean NOT NULL,
    PRIMARY KEY (project_id, snapshot_id),
    FOREIGN KEY (project_id, snapshot_id) REFERENCES asterism.source_snapshot (project_id, id)
);

CREATE TABLE asterism.evidence_item (
    project_id uuid NOT NULL,
    id uuid NOT NULL,
    snapshot_id uuid NOT NULL,
    start_offset integer NOT NULL CHECK (start_offset >= 0),
    end_offset integer NOT NULL CHECK (end_offset > start_offset),
    quotation text NOT NULL CHECK (btrim(quotation) <> ''),
    PRIMARY KEY (project_id, id),
    FOREIGN KEY (project_id, snapshot_id) REFERENCES asterism.source_snapshot (project_id, id)
);

CREATE TABLE asterism.claim_revision (
    project_id uuid NOT NULL,
    id uuid NOT NULL,
    claim_id uuid NOT NULL,
    revision integer NOT NULL CHECK (revision > 0),
    run_id uuid NOT NULL,
    scope_id uuid NOT NULL,
    subject_id uuid NOT NULL,
    work_id uuid NOT NULL,
    predicate text NOT NULL CHECK (predicate IN ('financing_target', 'financing_receipt')),
    event_state text NOT NULL CHECK (event_state IN ('proposed', 'completed')),
    attribution text NOT NULL CHECK (attribution = 'studio_announcement'),
    money_original text NOT NULL CHECK (btrim(money_original) <> ''),
    amount numeric(30, 6) NOT NULL CHECK (amount >= 0 AND amount <> 'NaN'::numeric),
    currency text NOT NULL CHECK (currency = 'INR'),
    unit text NOT NULL CHECK (unit = 'crore'),
    amount_kind text NOT NULL CHECK (amount_kind IN ('upper_bound', 'exact')),
    event_on date,
    recorded_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    PRIMARY KEY (project_id, id),
    UNIQUE (project_id, claim_id, revision),
    FOREIGN KEY (project_id, scope_id, run_id) REFERENCES asterism.run (project_id, scope_id, id),
    FOREIGN KEY (project_id, subject_id) REFERENCES asterism.entity (project_id, id),
    FOREIGN KEY (project_id, work_id) REFERENCES asterism.entity (project_id, id)
);

CREATE TABLE asterism.evidence_link (
    project_id uuid NOT NULL,
    claim_revision_id uuid NOT NULL,
    evidence_id uuid NOT NULL,
    PRIMARY KEY (project_id, claim_revision_id),
    FOREIGN KEY (project_id, claim_revision_id) REFERENCES asterism.claim_revision (project_id, id),
    FOREIGN KEY (project_id, evidence_id) REFERENCES asterism.evidence_item (project_id, id)
);

CREATE TABLE asterism.review_decision (
    project_id uuid NOT NULL,
    id uuid NOT NULL,
    claim_revision_id uuid NOT NULL,
    status text NOT NULL CHECK (status IN ('accepted', 'rejected', 'held')),
    basis text NOT NULL CHECK (
        basis IN ('prerecorded_fixture_v1', 'evidence_check_v1', 'required_review_unavailable')
    ),
    reason text NOT NULL CHECK (btrim(reason) <> ''),
    recorded_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    PRIMARY KEY (project_id, id),
    UNIQUE (project_id, claim_revision_id),
    UNIQUE (project_id, claim_revision_id, id),
    FOREIGN KEY (project_id, claim_revision_id) REFERENCES asterism.claim_revision (project_id, id)
);

CREATE TABLE asterism.publication (
    project_id uuid NOT NULL,
    claim_revision_id uuid NOT NULL,
    decision_id uuid NOT NULL,
    published_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    PRIMARY KEY (project_id, claim_revision_id),
    FOREIGN KEY (project_id, claim_revision_id, decision_id)
        REFERENCES asterism.review_decision (project_id, claim_revision_id, id)
);

CREATE TABLE asterism.audit_event (
    project_id uuid NOT NULL REFERENCES asterism.project (id),
    id uuid NOT NULL,
    event_type text NOT NULL CHECK (btrim(event_type) <> ''),
    recorded_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    claim_revision_id uuid,
    snapshot_id uuid,
    PRIMARY KEY (project_id, id),
    FOREIGN KEY (project_id, claim_revision_id) REFERENCES asterism.claim_revision (project_id, id),
    FOREIGN KEY (project_id, snapshot_id) REFERENCES asterism.source_snapshot (project_id, id)
);

CREATE INDEX ON asterism.evidence_item (project_id, snapshot_id);
CREATE INDEX ON asterism.claim_revision (project_id, scope_id, run_id);
CREATE INDEX ON asterism.evidence_link (project_id, evidence_id);
CREATE INDEX ON asterism.publication (project_id, published_at, claim_revision_id);
CREATE INDEX ON asterism.audit_event (project_id, recorded_at, id);

CREATE FUNCTION asterism.reject_revision_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'Rows in asterism.% are immutable', TG_TABLE_NAME
        USING ERRCODE = '23514';
END;
$$;

CREATE TRIGGER immutable_source_snapshot BEFORE UPDATE OR DELETE ON asterism.source_snapshot
    FOR EACH ROW EXECUTE FUNCTION asterism.reject_revision_mutation();

CREATE TRIGGER immutable_evidence_item BEFORE UPDATE OR DELETE ON asterism.evidence_item
    FOR EACH ROW EXECUTE FUNCTION asterism.reject_revision_mutation();

CREATE TRIGGER immutable_evidence_link BEFORE UPDATE OR DELETE ON asterism.evidence_link
    FOR EACH ROW EXECUTE FUNCTION asterism.reject_revision_mutation();

CREATE TRIGGER immutable_claim_revision BEFORE UPDATE OR DELETE ON asterism.claim_revision
    FOR EACH ROW EXECUTE FUNCTION asterism.reject_revision_mutation();

CREATE TRIGGER immutable_review_decision BEFORE UPDATE OR DELETE ON asterism.review_decision
    FOR EACH ROW EXECUTE FUNCTION asterism.reject_revision_mutation();

CREATE TRIGGER immutable_publication BEFORE UPDATE OR DELETE ON asterism.publication
    FOR EACH ROW EXECUTE FUNCTION asterism.reject_revision_mutation();
