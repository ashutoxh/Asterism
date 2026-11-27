ALTER TABLE asterism.review_decision
    DROP CONSTRAINT review_decision_basis_check,
    ADD CONSTRAINT review_decision_basis_check CHECK (
        basis IN (
            'prerecorded_fixture_v1',
            'evidence_check_v1',
            'required_review_unavailable',
            'local_text_v1'
        )
    );
