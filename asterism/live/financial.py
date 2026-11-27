"""Deterministic decimal normalization and consistency checks for live financial claims."""

from dataclasses import dataclass
from decimal import Decimal, localcontext
import re

_SCALES = {
    "unit": 0,
    "thousand": 3,
    "million": 6,
    "billion": 9,
    "lakh": 5,
    "crore": 7,
}
_CURRENCY_SYMBOLS = {
    "$": "USD",
    "US$": "USD",
    "US DOLLARS": "USD",
    "U.S. DOLLARS": "USD",
    "US DOLLAR": "USD",
    "U.S. DOLLAR": "USD",
    "DOLLARS": "USD",
    "DOLLAR": "USD",
    "C$": "CAD",
    "CANADIAN DOLLARS": "CAD",
    "CANADIAN DOLLAR": "CAD",
    "A$": "AUD",
    "AUSTRALIAN DOLLARS": "AUD",
    "AUSTRALIAN DOLLAR": "AUD",
    "NZ$": "NZD",
    "NEW ZEALAND DOLLARS": "NZD",
    "NEW ZEALAND DOLLAR": "NZD",
    "SINGAPORE DOLLARS": "SGD",
    "SINGAPORE DOLLAR": "SGD",
    "HK$": "HKD",
    "HONG KONG DOLLARS": "HKD",
    "HONG KONG DOLLAR": "HKD",
    "EUROS": "EUR",
    "EURO": "EUR",
    "POUNDS STERLING": "GBP",
    "POUND STERLING": "GBP",
    "BRITISH POUNDS": "GBP",
    "BRITISH POUND": "GBP",
    "POUNDS": "GBP",
    "RUPEES": "INR",
    "RUPEE": "INR",
    "SWISS FRANCS": "CHF",
    "SWISS FRANC": "CHF",
    "YEN": "JPY",
    "YUAN": "CNY",
    "RENMINBI": "CNY",
    "USD": "USD",
    "€": "EUR",
    "EUR": "EUR",
    "£": "GBP",
    "GBP": "GBP",
    "₹": "INR",
    "RS": "INR",
    "RS.": "INR",
    "INR": "INR",
    "¥": "JPY",
    "JPY": "JPY",
    "CAD": "CAD",
    "AUD": "AUD",
    "CHF": "CHF",
    "SGD": "SGD",
    "UAH": "UAH",
    "CNY": "CNY",
    "NZD": "NZD",
    "HKD": "HKD",
    "CAD$": "CAD",
    "AUD$": "AUD",
}
_HEADER_SCALE_WORDS = {
    "thousand": "thousand",
    "thousands": "thousand",
    "mn": "million",
    "million": "million",
    "millions": "million",
    "bn": "billion",
    "billion": "billion",
    "billions": "billion",
    "lakh": "lakh",
    "lakhs": "lakh",
    "crore": "crore",
    "crores": "crore",
    "cr": "crore",
}
_SCALE_WORDS = {
    **_HEADER_SCALE_WORDS,
    "k": "thousand",
    "m": "million",
    "b": "billion",
}
_NUMBER = re.compile(
    r"(?<!\d)(?:0|[1-9][0-9]{0,2}(?:,[0-9]{2,3})+|[1-9][0-9]*)(?:\.[0-9]+)?(?!\d)"
)
_YEAR = re.compile(r"\b(19\d{2}|20\d{2})\b")
_COMPLETED_TRANSFER_STATES = {"completed", "disbursed", "delivered"}
_NON_DISBURSED_CUES = re.compile(
    r"\b(?:pledge[ds]?|pledging|promised?|commitment\s+only|subject\s+to\s+(?:parliamentary\s+|congressional\s+)?appropriation|"
    r"not\s+yet\s+(?:disbursed|transferred|paid|delivered)|"
    r"no\s+(?:funds?|money|cash|tranches?)\s+(?:have\s+been\s+|were\s+)?(?:disbursed|transferred|paid|released)|"
    r"unfunded|pending\s+(?:appropriation|disbursement|approval)|"
    r"not\s+disbursed|undisbursed|proposed\s+request|requested\s+aid|authorized\s+only)\b",
    re.IGNORECASE,
)
_DISBURSEMENT_PROOF_CUES = re.compile(
    r"\b(?:actually\s+disbursed|disbursed\s+in\s+full|funds?\s+transferred|"
    r"cash\s+transferred|payment\s+completed|wire\s+completed|delivered\s+on)\b",
    re.IGNORECASE,
)
_COMMITTEE_CUES = re.compile(
    r"\b(?:campaign\s+committee|political\s+action\s+committee|\bpac\b|"
    r"victory\s+fund|leadership\s+pac|friends\s+of\s+|for\s+senate|for\s+congress|"
    r"fec\s+committee|principal\s+campaign)\b",
    re.IGNORECASE,
)
_RANGE_CUES = re.compile(
    r"(?:(?<![\d,])\d[\d,]*(?:\.\d+)?\s*(?:-|–|—|\bto\b)\s*(?:\$\s*)?\d[\d,]*(?:\.\d+)?|"
    r"\bbetween\b.+\band\b|\bvaluation\s+range\b|\bcategory\s+range\b)",
    re.IGNORECASE,
)
_CONTRACT_APPROVAL_ONLY_CUES = re.compile(
    r"\b(?:approved\s+(?:a\s+)?(?:possible\s+|proposed\s+)?(?:procurement\s+|equipment\s+)?(?:sale|contract)|"
    r"proposed\s+(?:procurement|sale|contract)|sale\s+approval|contract\s+approval|"
    r"authorized\s+(?:sale|contract)|"
    r"does\s+not\s+mean\s+a\s+(?:sale|contract)\s+has\s+been\s+concluded|not\s+yet\s+delivered)\b",
    re.IGNORECASE,
)
_DELIVERY_PROOF_CUES = re.compile(
    r"\b(?:delivered\s+to|delivery\s+completed|arrived\s+in|transferred\s+physical|"
    r"handed\s+over|received\s+delivery)\b",
    re.IGNORECASE,
)


def _alternatives(values):
    return "|".join(re.escape(token) for token in sorted(values, key=len, reverse=True))


_CURRENCY = _alternatives(_CURRENCY_SYMBOLS)
_SYMBOL_CURRENCY = _alternatives(
    token for token in _CURRENCY_SYMBOLS if not token[-1].isalpha()
)
_WORD_CURRENCY = _alternatives(
    token for token in _CURRENCY_SYMBOLS if token[-1].isalpha()
)
_SCALE = _alternatives(_SCALE_WORDS)
_CODES = _alternatives(set(_CURRENCY_SYMBOLS.values()))
_CURRENCY_TOKEN = re.compile(
    rf"(?<![a-z])(?:(?:{_SYMBOL_CURRENCY})|(?:{_WORD_CURRENCY})(?![a-z]))", re.I
)
_CURRENCY_ABBREV_SCALE = re.compile(
    rf"(?<![a-z])(?:(?:{_SYMBOL_CURRENCY})\s*|(?:{_WORD_CURRENCY})\s+)(?P<scale>[kmb])(?![a-z])",
    re.I,
)
_MONEY = re.compile(
    rf"(?<![\w.,])(?:(?P<open>\() *)?(?:(?P<sign>[+−-]) *)?(?:(?P<code>{_CODES}) *)?"
    rf"(?:(?P<currency>{_CURRENCY}) *)?"
    rf"(?:(?P<inner_sign>[−-]) *)?(?P<number>{_NUMBER.pattern})"
    rf"(?: *(?P<scale>{_SCALE})(?![a-z]))?"
    rf"(?: +(?P<suffix>{_CURRENCY})(?![a-z]))?(?P<close>\))?",
    re.I,
)


def _currency(text):
    match = _CURRENCY_TOKEN.search(text or "")
    return _CURRENCY_SYMBOLS[match.group().upper()] if match else None


def _scale(text):
    # Ignore bare single-letter tokens (e.g. "Form 10-K", "Table B", "Schedule M")
    # in headers/labels unless explicitly paired with a currency token ("$M", "USD B").
    found = next(
        (
            _HEADER_SCALE_WORDS[w]
            for w in re.findall(r"[a-z]+", (text or "").lower())
            if w in _HEADER_SCALE_WORDS
        ),
        None,
    )
    if found is not None:
        return found
    match = _CURRENCY_ABBREV_SCALE.search(text or "")
    return _SCALE_WORDS[match["scale"].lower()] if match else None


@dataclass(frozen=True)
class Figure:
    value: Decimal
    currency: str | None
    scale: str | None
    grouped: bool
    start: int
    end: int
    symbol: str

    def currency_in(self, declared):
        if self.symbol.upper() in {"$", "DOLLAR", "DOLLARS"} and declared in {
            "CAD",
            "AUD",
            "NZD",
            "SGD",
            "HKD",
        }:
            return declared
        if self.symbol == "¥" and declared == "CNY":
            return declared
        return self.currency


def _figures(text):
    figures = []
    previous_end = None
    for match in _MONEY.finditer(text):
        raw = match["number"]
        value = Decimal(raw.replace(",", ""))
        # A dash joining two numbers is a range delimiter. A second sign, an
        # opening accounting parenthesis or a sign before the first value is unary.
        gap = (
            text[previous_end : match.start()].strip()
            if previous_end is not None
            else None
        )
        negative = match["inner_sign"] or (match["sign"] in ("-", "−") and gap != "")
        if negative or (match["open"] and match["close"]):
            value = value.copy_negate()
        currency = match["code"] or match["suffix"] or match["currency"] or ""
        figures.append(
            Figure(
                value,
                _CURRENCY_SYMBOLS.get((currency or "").upper()),
                _SCALE_WORDS.get((match["scale"] or "").lower()),
                "," in raw,
                match.start("number"),
                match.end("number"),
                currency,
            )
        )
        previous_end = match.end()
    return figures


def _scaled(figure, scale):
    value = figure.value
    shift = _SCALES[scale]
    if value and value.adjusted() + shift >= 24:
        raise ValueError("Financial amount exceeds supported decimal storage range")
    with localcontext() as ctx:
        ctx.prec = max(34, len(value.as_tuple().digits) + shift + 6)
        number = value.scaleb(shift)
        rounded = number.quantize(Decimal("0.000001"))
    if number != rounded:
        raise ValueError("Financial amount exceeds supported decimal precision")
    return rounded


def _values(figures, fallback_scale):
    # Only a trailing scale qualifies an unscaled, ungrouped leading bound
    # ("1 to 2 million"). A separately written grouped figure alongside a scaled
    # figure ("$900,000 to $1.2 million") is already in units.
    trailing = figures[-1].scale if len(figures) > 1 else None
    any_scaled = any(f.scale for f in figures)
    return [
        _scaled(
            f,
            f.scale
            or (
                "unit"
                if f.grouped and any_scaled
                else trailing or fallback_scale
            ),
        )
        for f in figures
    ]


def normalize_financial(detail: dict) -> dict:
    raw = detail.get("amount_original") or ""
    label = detail.get("unit_label")
    declared = (detail.get("currency") or "").strip().upper()
    currency = (
        _CURRENCY_SYMBOLS.get(declared, declared) or _currency(raw) or _currency(label)
    )
    kind = detail["amount_kind"]
    figures = _figures(raw) if kind != "undisclosed" else []
    inline_scale = next((f.scale for f in figures if f.scale), None)
    scale = (
        detail.get("scale")
        or inline_scale
        or _scale(raw)
        or _scale(label)
        or "unit"
    )
    low = high = None
    if kind != "undisclosed":
        if len(figures) != (2 if kind == "range" else 1):
            raise ValueError(
                "Original amount must contain the numeric figure or both range bounds"
            )
        if any(f.currency and f.currency_in(currency) != currency for f in figures):
            raise ValueError("The original amount and its declared currency disagree")
        if _currency(label) and _currency(label) != currency:
            raise ValueError("The claimed unit label and currency disagree")
        inline_scales = {f.scale for f in figures if f.scale}
        if inline_scales and detail.get("scale") and scale not in inline_scales:
            raise ValueError("The original amount and its declared scale disagree")
        if _scale(label) and _scale(label) != scale:
            raise ValueError("The claimed unit label and scale disagree")
        values = _values(figures, scale)
        low, high = values[0], values[-1]
        if low > high:
            raise ValueError("Range lower bound exceeds upper bound")
    return {
        "currency": currency,
        "scale": scale if raw else None,
        "normalized_min": format(low, "f")
        if low is not None and kind != "upper_bound"
        else None,
        "normalized_max": format(high, "f")
        if high is not None and kind != "lower_bound"
        else None,
    }


def _is_range(text, left, right, fallback_scale="unit"):
    separator = text[left.end : right.start]
    separator = re.sub(rf"(?:{_SCALE}|{_CURRENCY})(?![a-z])", "", separator, flags=re.I)
    cleaned = separator.strip().casefold()
    is_separator = cleaned in {"-", "–", "—", "to"} or (
        cleaned == "and"
        and re.search(r"\bbetween\s*[^\d]*$", text[: left.start], re.I) is not None
    )
    if not is_separator:
        return False
    if left.currency and right.currency and left.currency != right.currency:
        return False
    # Prose such as "$50 million to 3 recipients" or "$500 to 600 agencies" uses
    # "to" as a preposition rather than an interval bound.
    if cleaned == "to" and left.currency and not right.currency and not right.scale:
        return False
    if left.scale and not right.scale and not (right.currency and right.grouped):
        return False
    try:
        low, high = _values([left, right], fallback_scale)
    except ValueError:
        return False
    return low <= high


def _resolved_header_currency(headers, passage, expected_currency):
    header_currency = _currency(headers)
    if header_currency:
        return header_currency
    if expected_currency in {"CAD", "AUD", "NZD", "SGD", "HKD", "CNY"}:
        for match in _CURRENCY_TOKEN.finditer(passage):
            token = match.group().upper()
            if (
                token not in {"$", "DOLLAR", "DOLLARS", "¥"}
                and _CURRENCY_SYMBOLS[token] == expected_currency
            ):
                return expected_currency
    return None


def _amount_has_evidence(financial, normalized, spans):
    figures = _figures(financial["amount_original"])
    expected = _values(figures, normalized["scale"])
    currency = normalized["currency"]
    headers = " ".join(s["quotation"] for s in spans if s.get("role") == "units")
    header_currency, header_scale = _currency(headers), _scale(headers)
    fallback_scale = header_scale or "unit"
    for span in spans:
        if span.get("role", "primary") not in ("primary", "qualification"):
            continue
        passage = span["quotation"]
        # Dates and footnote indices in a table are evidence for other fields.
        passage = re.sub(
            r"\[\d+\]|\b(?:FY|in|year)\s+(?:19|20)\d{2}\b", " ", passage, flags=re.I
        )
        resolved_currency = _resolved_header_currency(headers, passage, currency)
        actual = _figures(passage)
        for i in range(len(actual) - len(expected) + 1):
            group = actual[i : i + len(expected)]
            if len(group) == 2 and not _is_range(passage, *group, fallback_scale):
                continue
            if financial["amount_kind"] == "exact" and (
                (i > 0 and _is_range(passage, actual[i - 1], actual[i], fallback_scale))
                or (
                    i + 1 < len(actual)
                    and _is_range(passage, actual[i], actual[i + 1], fallback_scale)
                )
            ):
                continue
            currencies = {f.currency_in(resolved_currency) for f in group if f.currency}
            if not currencies and header_currency:
                currencies.add(header_currency)
            if currency and currencies != {currency}:
                continue
            if not currency:
                label = (financial.get("unit_label") or "").strip()
                if (
                    not label
                    or label.casefold() not in (headers + " " + passage).casefold()
                ):
                    continue
            try:
                if _values(group, fallback_scale) == expected:
                    return True
            except ValueError:
                continue
    return False


def _same_line_context(span: dict) -> str:
    # Restrict surrounding context to the same line/table row so adjacent rows in
    # a multi-row financial schedule cannot falsely disqualify each other.
    before = (span.get("context_before") or "").rsplit("\n", 1)[-1]
    after = (span.get("context_after") or "").split("\n", 1)[0]
    return "\n".join(part for part in (before, after) if part.strip())


def check_financial_consistency(claim: dict, cited_spans: list[dict]) -> str | None:
    """Return an unsupported reason when deterministic financial checks fail."""
    financial = claim.get("financial")
    if not financial:
        return None

    amount_kind = financial.get("amount_kind")
    amount_original = financial.get("amount_original")
    unit_label = financial.get("unit_label")
    if amount_kind != "undisclosed":
        if not amount_original:
            return (
                "Financial claim requires an original amount or an undisclosed status."
            )
        try:
            normalized = normalize_financial(financial)
        except ValueError as exc:
            return str(exc)
        if not normalized["currency"] and not unit_label:
            return "Financial claim is missing a currency or unit declaration."
        if not _amount_has_evidence(financial, normalized, cited_spans):
            return "The cited amount and units do not support the claimed financial figure."

    cited_text = "\n".join(span["quotation"] for span in cited_spans)
    period = financial.get("period")
    if period:
        claimed_years = set(_YEAR.findall(period))
        cited_years = set(_YEAR.findall(cited_text))
        if claimed_years and not (claimed_years <= cited_years):
            return "The claimed fiscal year or period does not appear in the cited evidence spans."

    event_state = financial.get("event_state")
    qualification_text = "\n".join(
        part
        for part in (
            cited_text,
            financial.get("qualification") or "",
            *(_same_line_context(span) for span in cited_spans),
        )
        if part
    )
    if (
        event_state in _COMPLETED_TRANSFER_STATES
        and _NON_DISBURSED_CUES.search(qualification_text)
        and not _DISBURSEMENT_PROOF_CUES.search(cited_text)
    ):
        return (
            "The cited evidence describes a pledge, promise, or non-disbursed stage "
            "rather than a completed payment or transfer."
        )

    record_type = financial.get("record_type")
    if (
        record_type in {"reported_income", "net_worth_estimate", "disclosed_holding"}
        and _COMMITTEE_CUES.search(cited_text)
        and not re.search(
            r"\b(?:personal\s+income|salary|dividend|capital\s+gain|personal\s+asset|net\s+worth)\b",
            cited_text,
            re.IGNORECASE,
        )
    ):
        return "The cited filing names a campaign committee or PAC receipt rather than personal holdings, income, or net worth."

    if (
        record_type == "net_worth_estimate"
        and amount_kind == "exact"
        and _RANGE_CUES.search(qualification_text)
    ):
        return "A disclosure range alone cannot establish an exact personal net worth."

    if (
        (record_type == "contract_delivery" or event_state == "delivered")
        and _CONTRACT_APPROVAL_ONLY_CUES.search(qualification_text)
        and not _DELIVERY_PROOF_CUES.search(cited_text)
    ):
        return "The cited evidence records an approved or proposed contract rather than a documented delivery."

    return None
