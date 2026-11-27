"""Question-driven source strategy guidance for public-web investigations."""

import re

_PUBLIC_DISCLOSURE = re.compile(
    r"\b(?:official|disclosure|financial\s+disclosure|holdings?|net\s+worth|"
    r"asset\w*|income|campaign\s+finance|committee\s+filing|pac|fec|oge|278e|"
    r"register\s+of\s+interests|blind\s+trust|divest\w*)\b",
    re.IGNORECASE,
)
_PUBLIC_FUNDING = re.compile(
    r"\b(?:bilateral|multilateral|foreign\s+aid|development\s+aid|"
    r"humanitarian\s+(?:aid|assistance|funding)|infrastructure\s+grant|public\s+grant|"
    r"donor|recipient|appropriation\w*|obligation\w*|disbursement\w*|"
    r"pledge\w*|procurement\s+contract\w*|oecd|world\s+bank|treasury|ministry\s+of\s+finance)\b",
    re.IGNORECASE,
)
_CORPORATE_REGISTRY = re.compile(
    r"\b(?:company|corporation|subsidiary|parent\s+company|holding\s+company|llc|ltd|inc|"
    r"sec\s+filing|10-k|10-q|form\s+d|8-k|edgar|cik|lei|gleif|companies\s+house|"
    r"shareholder|beneficial\s+owner|cin|mca|sebi|annual\s+report|investor\s+relations|"
    r"financing|valuation|revenue|equity|debt\s+facility)\b",
    re.IGNORECASE,
)


def select_source_strategy(question: str, keywords: list[str] | None = None) -> dict:
    """Choose public-record source guidance from the research question."""
    text = " ".join([question, *(keywords or [])])
    strategies: list[str] = []
    source_types: list[str] = []
    evidence_rules: list[str] = []
    connectors: list[str] = []

    if _PUBLIC_DISCLOSURE.search(text):
        strategies.append("public_disclosures")
        source_types.extend(
            [
                "dated official financial disclosure filings and statutory registers of interests",
                "committee and public electoral commission filings where applicable",
                "ethics office reports and audited public valuation notes",
            ]
        )
        evidence_rules.extend(
            [
                "Separate disclosed holdings, reported income, committee receipts, and net-worth estimates.",
                "Identify the named owner or recipient entity, filing period, exact amount or range, and reporter.",
                "Never treat a disclosure value range alone as an exact personal net worth.",
            ]
        )

    if _PUBLIC_FUNDING.search(text):
        strategies.append("public_funding")
        source_types.extend(
            [
                "official donor budget appropriations, treasury schedules, and statutory authorizations",
                "government or multilateral disbursement and transfer reports",
                "official procurement contract authorizations and separate delivery confirmations",
            ]
        )
        evidence_rules.extend(
            [
                "Identify donor, recipient, program, fiscal year, and form of support.",
                "Distinguish requests, authorizations, appropriations, obligations, and actual disbursements.",
                "Distinguish an approved contract or authorization ceiling from a documented delivery, and label annual vs cumulative valuation basis.",
            ]
        )

    if _CORPORATE_REGISTRY.search(text):
        strategies.append("corporate_ownership")
        source_types.extend(
            [
                "public corporate registry filings (SEC EDGAR, GLEIF LEI, national company registers)",
                "official investor-relations annual reports, governance disclosures, and legal/imprint pages",
            ]
        )
        evidence_rules.extend(
            [
                "Distinguish parent entities, subsidiaries, brands, and project vehicles using official identifiers where disclosed.",
                "Separate financing targets, commitments, disbursed cash, valuation, and revenue.",
            ]
        )
        connectors.extend(["sec_edgar", "gleif_lei"])

    if not strategies:
        strategies.append("general_web")
        source_types.extend(
            [
                "primary authoritative public records for the topic (e.g., peer-reviewed open-access studies such as PMC/PubMed, clinical trial registries, regulatory labels/filings, official government/agency reports, court dockets, or primary technical specifications)",
                "direct public PDFs and structured open-data/API records rather than secondary news rewrites, SEO blogs, or social forums",
            ]
        )
        evidence_rules.extend(
            [
                "Prefer primary evidence over secondary summaries and record exact attribution, dates, and origin IDs (such as DOI, NCT trial ID, docket, or filing number).",
                "Generate concise topic-specific evidence_criteria in the plan (for example, for medical/scientific studies: study design, population/sample size, intervention/dose, comparator or placebo rates, and limitations).",
                "Preserve qualifications, uncertainty, and scope limits directly from the cited passages.",
            ]
        )

    return {
        "strategies": strategies,
        "recommended_source_types": list(dict.fromkeys(source_types)),
        "evidence_rules": list(dict.fromkeys(evidence_rules)),
        "qualified_connectors": list(dict.fromkeys(connectors)),
    }
