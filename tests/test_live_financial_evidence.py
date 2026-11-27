import unittest

from asterism.live.financial import check_financial_consistency, normalize_financial
from asterism.live.publication import attach_provenance, support_error
from asterism.live.questions import _task_coverage


class FinancialEvidenceTest(unittest.TestCase):
    def check_amount(self, raw, passage, *, units=None, kind="exact", **details):
        financial = {
            "currency": "USD",
            "amount_original": raw,
            "amount_kind": kind,
            **details,
        }
        spans = [{"role": "primary", "quotation": passage}]
        if units:
            spans.append({"role": "units", "quotation": units})
        return check_financial_consistency({"financial": financial}, spans)

    def test_value_currency_and_magnitude_must_match_the_cited_figure(self):
        source = "The 2025 report records USD 1 million and EUR 9 billion."
        self.assertIsNotNone(
            self.check_amount("USD 9 billion", source, unit_label="USD billions")
        )
        self.assertIsNotNone(self.check_amount("USD 1 billion", source))
        self.assertIsNone(self.check_amount("USD 1 million", source))
        self.assertIsNotNone(self.check_amount("EUR 1 million", source, currency="EUR"))
        self.assertIsNone(
            self.check_amount("CAD 35", "CAD 35 was reported.", currency="CAD")
        )
        self.assertIsNotNone(self.check_amount("USD 35", "CAD 35 was reported."))
        self.assertIsNotNone(self.check_amount("USD 35", "CAD $35 was reported."))
        self.assertIsNone(self.check_amount("$35", "| $35 |", currency="CAD", units="Amounts in CAD"))

    def test_header_proves_units_but_does_not_supply_the_amount(self):
        self.assertIsNone(
            self.check_amount(
                "125",
                "| FY 2025 | 125 [1] |",
                units="Amounts in USD millions",
                scale="million",
            )
        )
        self.assertIsNotNone(
            self.check_amount(
                "1",
                "| FY 2025 | 125 [1] |",
                units="Amounts in USD millions",
                scale="million",
            )
        )
        self.assertIsNotNone(
            self.check_amount(
                "125 million", "| FY 2025 | 125 |", units="Amounts in USD billions"
            )
        )

    def test_signed_amounts_and_range_bounds(self):
        for text in ("-100", "−100", "($100)", "USD -100"):
            with self.subTest(text=text):
                value = normalize_financial(
                    {"amount_kind": "exact", "amount_original": text}
                )
                self.assertEqual(value["normalized_min"], "-100.000000")
        self.assertIsNotNone(self.check_amount("$100", "Net loss: ($100)"))
        interval = "$900,000–$1.2 million"
        value = normalize_financial(
            {"amount_kind": "range", "amount_original": interval}
        )
        self.assertEqual(value["normalized_min"], "900000.000000")
        self.assertEqual(value["normalized_max"], "1200000.000000")
        self.assertIsNone(self.check_amount(interval, interval, kind="range"))

        padding = " " * 2000
        self.assertIsNone(self.check_amount(interval, f"USD{padding}900,000 to USD{padding}1.2 million", kind="range"))
        self.assertIsNotNone(self.check_amount("$1 million", f"Total{padding}pending"))
        self.assertIsNotNone(self.check_amount("$900,000", interval))
        self.assertIsNotNone(
            self.check_amount(
                "$1 to $5", "$1 in grants plus $5 in loans.", kind="range"
            )
        )

    def test_conflicts_require_comparable_periods_and_distinct_ranges(self):
        def finding(
            i, url, amount, *, period_basis="annual", valuation="nominal", recipient="A"
        ):
            return dict(
                claim_revision_id=i,
                underlying_origin="Filing A",
                financial={},
                subject={"id": 1},
                object={"id": 2},
                predicate="received",
                period="2024",
                period_basis=period_basis,
                valuation_basis=valuation,
                owner_or_recipient=recipient,
                currency="USD",
                amount_kind="range",
                source_url=url,
                normalized_min=str(amount),
                normalized_max=str(amount + 5),
            )

        items = [
            finding(1, "a", 10),
            finding(2, "a", 10),
            finding(8, "a2", 10),
            finding(3, "b", 12),
            finding(4, "c", 30),
            finding(5, "d", 35, period_basis="cumulative"),
            finding(6, "e", 50, valuation="market"),
            finding(7, "f", 70, recipient="B"),
        ]
        attach_provenance(items)
        self.assertEqual(items[0]["conflict_claim_revision_ids"], [4])
        # Count only reports for this comparable claim and value, never conflicting
        # figures or unrelated recipients/periods/valuation bases sharing the filing.
        self.assertEqual(items[0]["origin_report_count"], 2)
        self.assertEqual(items[0]["independent_origin_count"], 1)
        self.assertEqual(items[4]["origin_report_count"], 1)
        self.assertEqual(items[7]["origin_report_count"], 1)

    def test_header_letters_prose_prepositions_and_currency_words(self):
        self.assertIsNone(
            self.check_amount(
                "125",
                "| FY 2025 | 125 |",
                units="Form 10-K (USD millions)",
                unit_label="Form 10-K (USD millions)",
                scale="million",
            )
        )
        self.assertIsNone(
            self.check_amount(
                "50",
                "| FY 2025 | 50 |",
                units="Table B: Amounts in USD",
                unit_label="Table B: Amounts in USD",
                scale="unit",
            )
        )
        self.assertIsNotNone(
            self.check_amount(
                "50 billion",
                "| FY 2025 | 50 |",
                units="Table B: Amounts in USD",
            )
        )
        self.assertIsNone(
            self.check_amount(
                "40",
                "| FY 2025 | 40 |",
                units="Schedule M (USD thousands)",
                scale="thousand",
            )
        )
        self.assertIsNone(
            self.check_amount(
                "12",
                "| FY 2025 | 12 |",
                units="Amounts in $M",
                scale="million",
            )
        )
        self.assertIsNone(
            self.check_amount(
                "80",
                "| FY 2025 | 80 |",
                units="Amounts in millions of US dollars",
                scale="million",
            )
        )
        self.assertIsNone(
            self.check_amount(
                "$35",
                "| $35 |",
                currency="CAD",
                units="Amounts in Canadian dollars",
            )
        )
        self.assertIsNone(
            self.check_amount(
                "$35",
                "All figures in CAD: $35",
                currency="CAD",
            )
        )
        self.assertIsNone(
            self.check_amount(
                "$50 million",
                "Treasury disbursed $50 million to 3 recipients in 2025.",
            )
        )
        self.assertIsNone(
            self.check_amount(
                "$500",
                "The agency paid $500 to 600 grantees in 2025.",
            )
        )
        self.assertIsNotNone(
            self.check_amount(
                "$10 million",
                "Grants ranged from $10 to 25 million in 2025.",
            )
        )

    def test_surrounding_context_is_same_line_and_shared_by_publication_gate(self):
        table = (
            "| Grid | FY 2024 | $50 million | Pledged, not yet disbursed |\n"
            "| Grid | FY 2025 | $12 million | Disbursed |"
        )
        row2 = "| Grid | FY 2025 | $12 million | Disbursed |"
        start = table.index(row2)
        claim = {
            "financial": {
                "amount_original": "$12 million",
                "currency": "USD",
                "scale": "million",
                "amount_kind": "exact",
                "event_state": "disbursed",
                "period": "FY 2025",
            }
        }
        row = {
            "verdict": "supported",
            "verdict_reason": "Matched",
            "claim": claim,
            "spans": [
                {
                    "role": "primary",
                    "quotation": row2,
                    "start_offset": start,
                    "end_offset": start + len(row2),
                }
            ],
        }
        self.assertIsNone(support_error(row, text=table))

        cherry_picked_doc = "Westland pledged $50 million to Southland in 2025; no funds have been disbursed."
        partial_quote = "$50 million to Southland in 2025"
        q_start = cherry_picked_doc.index(partial_quote)
        cherry_row = {
            "verdict": "supported",
            "verdict_reason": "Matched",
            "claim": {
                "financial": {
                    "amount_original": "$50 million",
                    "currency": "USD",
                    "scale": "million",
                    "amount_kind": "exact",
                    "event_state": "disbursed",
                    "period": "2025",
                }
            },
            "spans": [
                {
                    "role": "primary",
                    "quotation": partial_quote,
                    "start_offset": q_start,
                    "end_offset": q_start + len(partial_quote),
                }
            ],
        }
        self.assertIsNotNone(support_error(cherry_row, text=cherry_picked_doc))

    def test_unmapped_queries_still_attribute_coverage_on_multi_question_scopes(self):
        scope = {
            "questions": ["Q1", "Q2"],
            "query_questions": [{"query": "mapped-q1", "questions": ["Q1"]}],
        }
        tasks = [
            {
                "id": "d1",
                "kind": "discovery",
                "query": "mapped-q1",
                "status": "succeeded",
                "result": {"capture_task_ids": ["c1"]},
            },
            {
                "id": "d2",
                "kind": "discovery",
                "query": "added-query",
                "status": "succeeded",
                "result": {"capture_task_ids": ["c2"], "coverage_gap": True},
            },
            {
                "id": "c1",
                "kind": "capture",
                "snapshot_id": "s1",
                "source_url": "https://example.org/1",
                "status": "succeeded",
                "result": {},
            },
            {
                "id": "c2",
                "kind": "capture",
                "snapshot_id": "s2",
                "source_url": "https://example.org/2",
                "status": "succeeded",
                "result": {},
            },
        ]
        q1_queries, q1_sources, q1_gaps = _task_coverage(scope, "Q1", tasks)
        q2_queries, q2_sources, q2_gaps = _task_coverage(scope, "Q2", tasks)
        self.assertEqual(q1_queries, ["mapped-q1", "added-query"])
        self.assertEqual(q2_queries, ["added-query"])
        self.assertEqual(q2_sources, ["https://example.org/2"])
        self.assertEqual(q2_gaps, ["d2"])
