"""Versioned inputs and worker outputs for live investigations."""

import re
from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationInfo,
    field_validator,
    model_serializer,
    model_validator,
)
from pydantic.json_schema import SkipJsonSchema

from ..store import DomainError

ShortText = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=240, pattern=r"^[^\x00]*$"
    ),
]
LongText = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=4000, pattern=r"^[^\x00]*$"
    ),
]
Provider = Literal[
    "openai", "anthropic", "zai", "codex-cli", "claude-cli", "cursor-cli"
]


class UncertainCall(DomainError):
    """A dispatched provider operation may have incurred a charge."""


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Investigation(Contract):
    title: ShortText
    question: LongText
    keywords: list[ShortText] = Field(default_factory=list, max_length=20)


class Preview(Contract):
    question: LongText
    keywords: list[ShortText] = Field(default_factory=list, max_length=20)
    provider: Provider


class QueryQuestions(Contract):
    query: ShortText
    questions: list[ShortText] = Field(min_length=1, max_length=12)


class Scope(Contract):
    goal: LongText
    questions: list[ShortText] = Field(min_length=1, max_length=12)
    queries: list[ShortText] = Field(max_length=12)
    direct_url: SkipJsonSchema[
        Annotated[str, StringConstraints(min_length=1, max_length=2048)] | None
    ] = None
    query_questions: list[QueryQuestions] = Field(default_factory=list, max_length=12)
    date_from: date | None = None
    date_to: date | None = None
    strict_dates: bool = False
    domains: list[ShortText] = Field(default_factory=list, max_length=30)
    excluded_domains: list[ShortText] = Field(default_factory=list, max_length=30)
    exclusions: list[ShortText] = Field(default_factory=list, max_length=20)
    evidence_criteria: list[ShortText] = Field(default_factory=list, max_length=8)

    @field_validator("domains", "excluded_domains")
    @classmethod
    def validate_domains(cls, domains):
        result = []
        for domain in domains:
            domain = domain.lower().rstrip(".")
            if not re.fullmatch(
                r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*", domain
            ):
                raise ValueError("Enter a hostname such as example.org")
            if domain not in result:
                result.append(domain)
        return result

    @model_validator(mode="after")
    def validate_scope(self, info: ValidationInfo):
        if self.direct_url is not None and (
            self.queries or not (info.context or {}).get("direct_capture")
        ):
            raise ValueError(
                "Direct capture requires a separately approved URL follow-up"
            )
        if not self.queries and self.direct_url is None:
            raise ValueError("Approve at least one search query or a direct capture URL")
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("The start date must precede the end date")
        linked = set()
        for link in self.query_questions:
            if (
                link.query in linked
                or link.query not in self.queries
                or not set(link.questions) <= set(self.questions)
            ):
                raise ValueError(
                    "Each query assignment must reference an approved query and questions"
                )
            linked.add(link.query)
        return self

    @model_serializer(mode="wrap")
    def serialize_scope(self, handler):
        data = handler(self)
        if not self.query_questions:
            # Scopes saved before query attribution retain their original representation.
            data.pop("query_questions", None)
        if self.direct_url is None:
            data.pop("direct_url", None)
        if not self.evidence_criteria:
            data.pop("evidence_criteria", None)
        if not self.strict_dates:
            data.pop("strict_dates", None)
        return data


class Roles(Contract):
    planning: Provider
    discovery: Provider
    extraction: Provider
    verification: Provider


NetworkRequestLimit = Annotated[int, Field(ge=1, le=200)]
REVIEW_BATCH_LIMIT = 50


class StartRun(Contract):
    scope: Scope
    roles: Roles
    request_id: UUID
    workers: int = Field(default=3, ge=1, le=3)
    max_calls: int | None = Field(default=None, ge=1, le=10_000)
    question: LongText
    keywords: list[ShortText] = Field(default_factory=list, max_length=20)
    propose_follow_ups: bool = False
    max_network_requests: NetworkRequestLimit = 50


class Review(Contract):
    decision: Literal["approve", "reject"]
    reason: LongText


class BatchReview(Contract):
    candidate_ids: list[UUID] = Field(min_length=1, max_length=REVIEW_BATCH_LIMIT)
    decision: Literal["approve", "reject"]
    reason: LongText


class CapturedPage(Contract):
    url: str
    title: ShortText
    text: str
    published_on: date | None
    content_type: str
    retrieved_at: datetime
    digest: str
    raw_bytes: bytes | None = Field(default=None, exclude=True)
    pdf_evidence: dict | None = Field(default=None, exclude=True)
    registry_evidence: dict | None = Field(default=None, exclude=True)
    discovered_links: list[str] = Field(default_factory=list, exclude=True)


IdentifierNamespace = Literal[
    "LEI",
    "SEC_CIK",
    "UK_CRN",
    "IN_CIN",
    "FEC_ID",
    "OFFICIAL_ID",
    "ISO_COUNTRY",
]


class EntityIdentifier(Contract):
    namespace: IdentifierNamespace
    value: ShortText


class Entity(Contract):
    name: ShortText
    kind: Literal[
        "person", "organization", "place", "work", "event", "concept", "other"
    ]
    context: ShortText
    identifiers: list[EntityIdentifier] = Field(default_factory=list, max_length=6)


class LegacyEntity(Contract):
    name: ShortText
    kind: Literal[
        "person", "organization", "place", "work", "event", "concept", "other"
    ]
    context: ShortText


class Qualifier(Contract):
    name: ShortText
    value: ShortText


SpanRole = Literal["primary", "entity", "period", "units", "qualification"]


class EvidenceSpan(Contract):
    role: SpanRole
    quotation: LongText
    start_offset: int | None = Field(default=None, ge=0)
    end_offset: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def valid_offsets(self):
        if (self.start_offset is None) != (self.end_offset is None):
            raise ValueError("Provide both start_offset and end_offset or omit both")
        if (
            self.start_offset is not None
            and self.end_offset is not None
            and self.end_offset <= self.start_offset
        ):
            raise ValueError("Span end_offset must exceed start_offset")
        return self


FinancialRecordType = Literal[
    "disclosed_holding",
    "reported_income",
    "committee_receipt",
    "net_worth_estimate",
    "aid_request",
    "aid_authorization",
    "aid_appropriation",
    "aid_obligation",
    "aid_disbursement",
    "contract_approval",
    "contract_delivery",
    "funding_target",
    "funding_commitment",
    "funding_receipt",
    "other_financial",
]


class FinancialDetail(Contract):
    amount_original: ShortText | None = None
    currency: ShortText | None = None
    scale: Literal["unit", "thousand", "million", "billion", "lakh", "crore"] | None = (
        None
    )
    amount_kind: Literal[
        "exact", "upper_bound", "lower_bound", "range", "estimate", "undisclosed"
    ]
    event_state: Literal[
        "proposed",
        "pledged",
        "authorized",
        "appropriated",
        "obligated",
        "committed",
        "completed",
        "disbursed",
        "delivered",
        "disclosed",
        "reported",
        "cancelled",
        "undisclosed",
    ]
    period: ShortText | None = None
    unit_label: ShortText | None = None
    qualification: LongText | None = None
    record_type: FinancialRecordType | None = None
    owner_or_recipient: ShortText | None = None
    valuation_basis: ShortText | None = None
    period_basis: Literal["annual", "cumulative", "point_in_time", "period"] | None = (
        None
    )


class LegacyClaim(Contract):
    subject: LegacyEntity
    relationship: ShortText
    object: LegacyEntity
    statement: LongText
    attribution: ShortText
    qualifiers: list[Qualifier] = Field(max_length=12)
    excerpt: LongText


MAX_EVIDENCE_SPANS = 6


class Claim(Contract):
    subject: Entity
    relationship: ShortText
    object: Entity
    statement: LongText
    attribution: ShortText
    qualifiers: list[Qualifier] = Field(max_length=12)
    excerpt: LongText
    spans: list[EvidenceSpan] = Field(
        default_factory=list, max_length=MAX_EVIDENCE_SPANS
    )
    financial: FinancialDetail | None = None
    underlying_origin: ShortText | None = None

    def legacy_dump(self) -> dict:
        return {
            "subject": {
                "name": self.subject.name,
                "kind": self.subject.kind,
                "context": self.subject.context,
            },
            "relationship": self.relationship,
            "object": {
                "name": self.object.name,
                "kind": self.object.kind,
                "context": self.object.context,
            },
            "statement": self.statement,
            "attribution": self.attribution,
            "qualifiers": [item.model_dump(mode="json") for item in self.qualifiers],
            "excerpt": self.excerpt,
        }


class Extraction(Contract):
    claims: list[Claim] = Field(max_length=12)


class Verdict(Contract):
    status: Literal["supported", "unsupported", "uncertain_identity", "out_of_scope"]
    reason: LongText
    answered_question_ids: list[UUID] = Field(default_factory=list, max_length=12)


class ProposedFollowUp(Contract):
    question_id: UUID
    source_snapshot_id: UUID | None = None
    kind: Literal["query", "url", "registry"]
    target: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=2400, pattern=r"^[^\x00]*$"
        ),
    ]
    rationale: LongText
    domains: list[ShortText] = Field(default_factory=list, max_length=10)
    max_calls: int | None = Field(default=None, ge=1, le=500)


class ReassessmentPlan(Contract):
    stop_reason: LongText
    proposals: list[ProposedFollowUp] = Field(default_factory=list, max_length=5)


class ApproveFollowUp(Contract):
    request_id: UUID
    reason: LongText
    target: (
        Annotated[
            str,
            StringConstraints(
                strip_whitespace=True,
                min_length=1,
                max_length=2400,
                pattern=r"^[^\x00]*$",
            ),
        ]
        | None
    ) = None
    domains: list[ShortText] | None = Field(default=None, max_length=30)
    excluded_domains: list[ShortText] | None = Field(default=None, max_length=30)
    workers: int | None = Field(default=None, ge=1, le=3)
    max_calls: int | None = Field(default=None, ge=1, le=10_000)
    max_network_requests: NetworkRequestLimit | None = None
    propose_follow_ups: bool = False


class DismissFollowUp(Contract):
    reason: LongText


class MergeRequest(Contract):
    source_id: UUID
    target_id: UUID
    reason: LongText


class UndoMergeRequest(Contract):
    reason: LongText
