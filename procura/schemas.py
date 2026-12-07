"""Shared data formats for every Procura specialist.

Every specialist returns an `Envelope`, so Amber (or any other agent) can read
any specialist's output the same way:

    {
      "specialist": "spec_compliance",
      "result": {...},              # specialist-specific payload
      "sources": [Source, ...],     # every document location used
      "confidence": 0.0-1.0,
      "needs_human": true/false,
      "human_review_reasons": [...],
      "meta": {model, cost_usd, latency_s, ...}
    }

Specialists chain by passing these objects (or their JSON) to each other.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


# --------------------------------------------------------------------------
# Sources and evidence
# --------------------------------------------------------------------------


class Source(BaseModel):
    """A location inside a document, so a person can check the claim."""

    doc_id: str = Field(description="Document identifier, e.g. 'spec_262413'")
    doc_title: Optional[str] = None
    page: Optional[int] = Field(default=None, description="1-indexed page number")
    section: Optional[str] = Field(default=None, description="e.g. '2.3.B'")
    row: Optional[int] = Field(default=None, description="Row number for tables/CSV")
    url: Optional[str] = None
    quote: Optional[str] = Field(
        default=None, description="Verbatim text from the document supporting the claim"
    )
    verified: bool = Field(
        default=False,
        description="True only if `quote` was found verbatim (after whitespace normalisation) in the document",
    )


class EvidenceLevel(str, Enum):
    """How strong the evidence behind a finding is. Drives confidence."""

    EXACT = "exact"  # verbatim quote verified + deterministic value check agrees
    NORMALIZED = "normalized"  # verified quote, values match after unit normalisation
    TEXTUAL = "textual"  # verified quote, judged by the LLM (no numeric check possible)
    INFERRED = "inferred"  # LLM judgement without a verifiable quote
    NONE = "none"  # nothing found


# --------------------------------------------------------------------------
# Common envelope
# --------------------------------------------------------------------------


class RunMeta(BaseModel):
    model: Optional[str] = None
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    latency_s: float = 0.0
    llm_calls: int = 0
    web_searches: int = Field(default=0, description="Searches run (web or local library)")
    started_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class Envelope(BaseModel):
    specialist: str
    version: str = "0.1.0"
    result: dict[str, Any]
    sources: list[Source] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0)
    needs_human: bool = False
    human_review_reasons: list[str] = Field(default_factory=list)
    meta: RunMeta = Field(default_factory=RunMeta)


# --------------------------------------------------------------------------
# Spec compliance
# --------------------------------------------------------------------------


class Requirement(BaseModel):
    """One checkable requirement pulled from a spec section."""

    req_id: str = Field(description="Stable id, e.g. 'R-2.3.B-1'")
    section: str = Field(description="Spec paragraph, e.g. '2.3.B'")
    text: str = Field(description="The requirement in the spec's own words (verbatim)")
    attribute: str = Field(description="What is constrained, e.g. 'short-circuit rating'")
    operator: Literal[">=", "<=", "==", "in", "present", "text"] = Field(
        description="'>=' minimum, '<=' maximum, '==' exact, 'in' one of, 'present' must be provided, 'text' qualitative"
    )
    value: Optional[str] = Field(default=None, description="Required value with unit, e.g. '65 kA'")
    critical: bool = Field(
        default=False, description="True for safety, rating, code-listing or fit requirements"
    )
    source: Source
    origin: Literal["spec", "buyer"] = Field(
        default="spec", description="'spec' = pulled from the spec document; 'buyer' = typed in by the buyer"
    )
    added_at: Optional[str] = Field(default=None, description="When a buyer-added requirement was added (ISO)")
    language: Optional[str] = Field(default=None, description="ISO 639-1 language of the spec text, e.g. 'de'")
    attribute_local: Optional[str] = Field(default=None, description="The attribute in the spec's own language")
    text_en: Optional[str] = Field(default=None, description="English translation of `text` (verbatim quote) when "
                                                             "the spec is not in English")
    allows_equivalent: bool = Field(default=False, description="The spec lets bidders offer an equivalent of the "
                                                               "named product ('or equivalent', 'або еквівалент')")
    group: Literal["technical", "eligibility"] = Field(
        default="technical", description="'technical' = what is offered; 'eligibility' = who offers it (registration, "
                                         "qualification, declarations)")


class ComplianceStatus(str, Enum):
    COMPLIES = "complies"
    DEVIATES = "deviates"
    MISSING = "missing"  # submittal does not address it
    NEEDS_REVIEW = "needs_review"  # evidence conflicts or cannot be verified


class ComplianceFinding(BaseModel):
    requirement: Requirement
    status: ComplianceStatus
    submitted_value: Optional[str] = None
    evidence: list[Source] = Field(default_factory=list)
    evidence_level: EvidenceLevel = EvidenceLevel.NONE
    confidence: float = Field(ge=0.0, le=1.0)
    explanation: str
    explanation_local: Optional[str] = Field(default=None, description="The model's explanation in the documents' "
                                                                       "language when they are not in English")
    needs_human: bool = False


class ComplianceReport(BaseModel):
    package: str
    vendor: str
    spec_doc_id: str
    submittal_doc_ids: list[str]
    findings: list[ComplianceFinding]
    summary: dict[str, int] = Field(
        default_factory=dict, description="Counts by status"
    )
    critical_deviations: list[str] = Field(
        default_factory=list, description="req_ids of critical requirements that deviate or are missing"
    )
    recommendation: Literal["approve", "approve_as_noted", "revise_and_resubmit", "reject", "needs_review"]
    language: Optional[str] = Field(default=None, description="Language results are also given in (the spec's), "
                                                              "or null when everything is English")
    coverage: Optional[dict[str, Any]] = Field(default=None, description="Spec coverage (procura.coverage) when this "
                                               "run extracted the requirements")


# --------------------------------------------------------------------------
# Bid leveling
# --------------------------------------------------------------------------


class ScopeItem(BaseModel):
    """One line of the leveling checklist: what every bid should cover."""

    scope_id: str
    description: str
    allowance_usd: Optional[float] = Field(
        default=None, description="Estimator's allowance used as a plug when no bidder priced the item"
    )
    allowance_source: Optional[str] = None


class ScopeStatus(str, Enum):
    INCLUDED = "included"
    EXCLUDED = "excluded"
    BY_OTHERS = "by_others"
    NOT_ADDRESSED = "not_addressed"
    CLARIFIED = "clarified"  # included with conditions or partially


class PlugMethod(str, Enum):
    NONE = "none"  # no adjustment needed
    BIDDER_PRICE = "bidder_price"  # this bidder priced it separately
    OTHER_BIDDERS = "other_bidders"  # median of what other bidders priced it at
    ALLOWANCE = "allowance"  # estimator's checklist allowance
    UNPRICED = "unpriced"  # gap that nobody priced: human must price it


class LeveledLine(BaseModel):
    scope_id: str
    description: str
    status: ScopeStatus
    bid_amount_usd: Optional[float] = None
    adjustment_usd: float = 0.0
    plug_method: PlugMethod = PlugMethod.NONE
    plug_basis: Optional[str] = None
    evidence: list[Source] = Field(default_factory=list)
    note: Optional[str] = None


class Adjustment(BaseModel):
    kind: Literal["scope_gap", "compliance_cure", "arithmetic"]
    description: str
    amount_usd: float
    basis: str
    sources: list[Source] = Field(default_factory=list)


class CommercialRisk(BaseModel):
    kind: Literal["escalation", "short_validity", "arithmetic_error", "hidden_exclusion", "payment_terms",
                  "warranty", "non_compliance", "lead_time", "other"]
    severity: Literal["low", "medium", "high"]
    description: str
    sources: list[Source] = Field(default_factory=list)


class VendorLevel(BaseModel):
    vendor_id: str
    vendor_name: str
    base_bid_usd: Optional[float]
    line_items_sum_usd: Optional[float] = None
    adjustments: list[Adjustment] = Field(default_factory=list)
    adjusted_total_usd: Optional[float] = None
    unpriced_gaps: list[str] = Field(default_factory=list)
    lines: list[LeveledLine]
    risks: list[CommercialRisk] = Field(default_factory=list)
    lead_time_weeks: Optional[tuple[float, float]] = None
    lead_time_source: Optional[Source] = None
    validity_days: Optional[int] = None
    compliance_recommendation: Optional[str] = None
    critical_deviations: list[str] = Field(default_factory=list)
    award_eligibility: Literal["eligible", "conditional", "ineligible"] = "eligible"
    eligibility_reason: Optional[str] = None
    rank: Optional[int] = None


class BidLevelingReport(BaseModel):
    package: str
    vendors: list[VendorLevel]
    recommended_vendor_id: Optional[str]
    runner_up_vendor_id: Optional[str] = None
    award_reasons: list[str]
    spread_usd: Optional[float] = Field(default=None, description="Adjusted total of runner-up minus recommended")
    currency: str = Field(default="USD", description="ISO currency of every amount in this report (the bids' own; "
                                                     "fields named *_usd hold amounts in this currency)")


# --------------------------------------------------------------------------
# Lead time + delivery risk
# --------------------------------------------------------------------------


class LeadTimeForecast(BaseModel):
    tag: str
    description: str
    vendor: Optional[str] = None
    category: Optional[str] = Field(default=None, description="History category used, e.g. 'switchboard'")
    quoted_weeks: Optional[tuple[float, float]] = None
    clock_basis: Literal["order", "approval", "unknown"] = "unknown"
    clock_start_p50: Optional[str] = Field(default=None, description="Median date the vendor's clock starts")
    arrival_p10: Optional[str] = None
    arrival_p50: Optional[str] = None
    arrival_p90: Optional[str] = None
    weeks_from_as_of_p50: Optional[float] = None
    slip_ratio_p50: Optional[float] = Field(default=None, description="Median actual/quoted from history")
    history_n: int = 0
    drivers: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0, default=0.0)
    needs_human: bool = False
    sources: list[Source] = Field(default_factory=list)


class RiskAction(BaseModel):
    action: str
    trigger: str
    p_late_after: Optional[float] = Field(default=None, description="Probability of missing need-by if done")
    cost_usd: Optional[float] = None
    needs_approval: bool = True


class DeliveryRiskItem(BaseModel):
    tag: str
    description: str
    activity_id: Optional[str] = None
    activity_name: Optional[str] = None
    need_by: Optional[str] = None
    total_float_days: Optional[int] = None
    forecast: Optional[LeadTimeForecast] = None
    p_late: Optional[float] = None
    late_days_p90: Optional[float] = None
    expected_critical_slip_days: Optional[float] = None
    severity: Literal["high", "medium", "low", "unlinked"]
    reasons: list[str] = Field(default_factory=list)
    actions: list[RiskAction] = Field(default_factory=list)
    rank: Optional[int] = None


class DeliveryRiskReport(BaseModel):
    as_of: str
    items: list[DeliveryRiskItem]
    top_risks: list[str]
    unlinked_records: list[str]


# --------------------------------------------------------------------------
# Vendor pre-qualification
# --------------------------------------------------------------------------


class PrequalCriterion(BaseModel):
    """One thing a seller must prove about itself before its bid can be awarded."""

    crit_id: str = Field(description="Stable id, e.g. 'Q-INS-1'")
    category: Literal["licensing", "insurance", "bonding", "safety", "financial", "experience", "legal"]
    text: str = Field(description="The criterion in plain words")
    kind: Literal["money", "number", "duration", "date", "present", "text"] = Field(
        description="How the code checks it: money / number / duration compare values, date checks an expiry "
                    "against `value` (ISO date), present = a document or statement must exist, text = judged")
    operator: Literal[">=", "<=", "==", "present", "text"] = "present"
    value: Optional[str] = Field(default=None, description="e.g. '2,000,000 USD', '1.0', '5 years', '2027-12-31'. "
                                 "'{bid_total}' = the seller's leveled bid; '{required_through}' = the project's "
                                 "date insurance must stay in force until")
    critical: bool = False
    source: Optional[Source] = None


class PrequalStatus(str, Enum):
    MEETS = "meets"
    FAILS = "fails"
    MISSING = "missing"
    EXPIRES_EARLY = "expires_early"  # a certificate lapses before the date it must stay valid
    NEEDS_REVIEW = "needs_review"


class PrequalFinding(BaseModel):
    criterion: PrequalCriterion
    status: PrequalStatus
    stated_value: Optional[str] = None
    required_value: Optional[str] = Field(default=None, description="The value checked against, after placeholders")
    evidence: list[Source] = Field(default_factory=list)
    evidence_level: EvidenceLevel = EvidenceLevel.NONE
    confidence: float = Field(ge=0.0, le=1.0)
    explanation: str
    needs_human: bool = False


class PrequalReport(BaseModel):
    vendor_id: str
    vendor: str
    as_of: str
    required_through: Optional[str] = None
    bid_total_usd: Optional[float] = Field(default=None, description="Leveled bid used for the bonding check")
    findings: list[PrequalFinding]
    summary: dict[str, int] = Field(default_factory=dict)
    decision: Literal["prequalified", "conditional", "not_prequalified", "needs_review"]
    decision_reasons: list[str] = Field(default_factory=list)
    document_requests: list[str] = Field(default_factory=list, description="What to ask the seller for; a person "
                                         "approves before anything is sent")
    award_check: Optional[str] = Field(default=None, description="Set when a leveling result was given: whether "
                                       "its recommended award can stand")


# ---------------------------------------------------------------------------
# Interface checks (between packages)
# ---------------------------------------------------------------------------


class InterfaceStatus(str, Enum):
    PASS = "pass"
    INVESTIGATE = "investigate"  # may be fine, but depends on something the documents do not settle
    FAIL = "fail"
    INDETERMINATE = "indeterminate"  # a rating needed for the check is not in the documents


class Rating(BaseModel):
    package: str
    name: str = Field(description="One of the rating names in procura.specialists.interfaces.RATINGS")
    value: str = Field(description="As the document states it, with units")
    source: Source
    used: bool = Field(default=True, description="False when the quote or the value could not be verified")
    note: Optional[str] = None


class InterfaceCheck(BaseModel):
    check_id: str
    check: str = Field(description="e.g. 'fault_duty', 'voltage_match', 'secondary_protection'")
    between: list[str] = Field(description="Package tags: [source, load], or one tag for a check on one package")
    status: InterfaceStatus
    detail: str = Field(description="The arithmetic, with every number shown")
    basis: str = Field(description="The engineering rule or standard the check follows")
    assumptions: list[str] = Field(default_factory=list)
    inputs: list[Source] = Field(default_factory=list, description="The verified quotes the check used")


class InterfaceReport(BaseModel):
    packages: dict[str, str] = Field(description="Package tag -> kind")
    links: list[list[str]] = Field(description="[source, load] pairs: power flows from the first to the second")
    ratings: list[Rating]
    available_fault_a: dict[str, Optional[float]] = Field(
        default_factory=dict, description="Worst-case symmetrical fault current at each package's line terminals")
    checks: list[InterfaceCheck]
    summary: dict[str, int] = Field(default_factory=dict)
    decision: Literal["coordinated", "investigate", "conflict", "incomplete"]
    not_checked: list[str] = Field(default_factory=list, description="What this specialist does not cover")
