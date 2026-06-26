"""Pydantic schemas for UBP Conversion output (copied for the section_api service).

Identical contract to
coupa-finance/agent/sub_agents/ubp_conversion/schemas/models.py so the two
approaches (agent_engine_v2 and section_api) produce the SAME JSON shape.
"""

from pydantic import BaseModel, Field
from typing import Optional, List, Union


# ── SECTION 1: Key Metrics ────────────────────────────────────────────────────

class MetricCard(BaseModel):
    value: Optional[Union[float, str]] = None
    source: Optional[str] = None
    hasData: bool = False
    unit: Optional[str] = None


class KeyMetrics(BaseModel):
    currentACV: MetricCard
    estimatedP2PSum: MetricCard
    customerTier: MetricCard
    estUBPListACV: MetricCard


# ── SECTION 2: Customer Archetype ────────────────────────────────────────────

class CustomerArchetype(BaseModel):
    archetype: Optional[int] = None
    status: str
    statusMessage: Optional[str] = None
    hasData: bool = False
    rpi: Optional[float] = None
    heatLevel: Optional[str] = None


# ── SECTION 3: Estimated UBP Pricing ─────────────────────────────────────────

class PricingRow(BaseModel):
    lineItem: str
    pricingMethod: str
    estListACV: float
    at30Disc: float
    at40Disc: float
    at65Disc: float


class PricingTotals(BaseModel):
    totalEstListACV: float
    total30Disc: float
    total40Disc: float
    total65Disc: float


class EstimatedUBPPricing(BaseModel):
    title: str = "Estimated UBP Pricing"
    calculationMethod: str
    pricingRows: List[PricingRow]
    totals: PricingTotals
    hasData: bool = True


# ── SECTION 4: Compose Package (3 tiers) ─────────────────────────────────────

class ComposeTier(BaseModel):
    tierLabel: str            # "Good" / "Better" / "Best"
    tierName: str             # "Individual" / "Multi" / "Universal"
    percentOfP2P: int         # 30 / 45 / 60
    estListACV: float
    features: List[str]
    isRecommended: bool = False
    scenario: Optional[str] = None
    renewalDiscount: Optional[str] = None
    minUplift: Optional[str] = None


class ComposePackage(BaseModel):
    title: str = "Coupa Compose Package"
    tiers: List[ComposeTier]  # always 3: Good, Better, Best
    hasData: bool = False


# ── SECTION 5: Sales Plays ────────────────────────────────────────────────────

class SalesPlay(BaseModel):
    name: str
    description: Optional[str] = None
    targetArchetypes: Optional[List[int]] = None
    accountCount: Optional[int] = None
    isRecommended: bool = False


class SalesPlays(BaseModel):
    title: str = "Sales Plays"
    subtitle: str = "Recommended play is highlighted"
    plays: List[SalesPlay]
    hasData: bool = False


# ── SECTION 6: Promotions Available ──────────────────────────────────────────

class Promotion(BaseModel):
    name: str
    description: str
    requirements: str
    accountEligibility: str


class PromotionsAvailable(BaseModel):
    title: str = "Promotions Available"
    subtitle: str = "Negotiation tools — not widely published to market"
    promotions: List[Promotion]
    hasData: bool = False


# ── SECTION 7: AE Talk Track ─────────────────────────────────────────────────

class TalkingPoint(BaseModel):
    point: str
    context: Optional[str] = None


class AETalkTrack(BaseModel):
    title: str = "AE Talk Track"
    subtitle: str = "Tailored to archetype, value story, and known concerns"
    talkingPoints: List[TalkingPoint]
    hasData: bool = False


# ── SECTION 8: Objection Handling ────────────────────────────────────────────

class Objection(BaseModel):
    objection: str
    suggestedResponse: str


class ObjectionHandling(BaseModel):
    title: str = "Objection Handling"
    objections: List[Objection]
    hasData: bool = False


# ── SECTION 9: Open Questions ─────────────────────────────────────────────────

class OpenQuestion(BaseModel):
    question: str
    priority: Optional[str] = Field(None, description="high/medium/low")
    owner: Optional[str] = Field(None, description="Deal Desk/Sales")


class OpenQuestions(BaseModel):
    title: str = "Open Questions / Data Gaps"
    subtitle: str = "Items requiring Deal Desk / CVM Ops resolution before quote"
    questions: List[OpenQuestion]
    hasData: bool = False


# ── Metadata & Confidence ─────────────────────────────────────────────────────

class DataConfidence(BaseModel):
    level: str = Field(..., description="high/medium/low/directional")
    message: str


class Metadata(BaseModel):
    accountName: str
    timestamp: str
    source: str = "ubp_conversion_agent"


# ── Root Output ───────────────────────────────────────────────────────────────

class UBPConversionOutput(BaseModel):
    metadata: Metadata
    description: str = "Sales play for converting to Usage-Based Pricing (UBP) + Coupa Compose."
    status: str
    dataConfidence: DataConfidence
    keyMetrics: KeyMetrics
    customerArchetype: CustomerArchetype
    estimatedUBPPricing: EstimatedUBPPricing
    composePackage: ComposePackage
    salesPlays: SalesPlays
    promotionsAvailable: PromotionsAvailable
    aeTalkTrack: AETalkTrack
    objectionHandling: ObjectionHandling
    openQuestions: OpenQuestions
