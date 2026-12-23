"""Data structures shared by the pipeline steps."""
from decimal import Decimal
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field


class Category(str, Enum):
    MEAL = "meal"
    TRANSPORT = "transport"
    ACCOMMODATION = "accommodation"
    EQUIPMENT = "equipment"
    SOFTWARE = "software"
    SERVICES = "services"
    OTHER = "other"


class TransportType(str, Enum):
    PUBLIC = "public"
    TAXI = "taxi"
    OTHER = "other"
    NONE = "none"


class LineItem(BaseModel):
    description: str
    amount: float = Field(description="Line total in the document currency, as printed.")
    category: Category
    is_alcohol: bool = Field(description="True for beer, wine, spirits, cocktails etc.")
    is_personal: bool = Field(
        description="True if the item itself is for private use or entertainment, "
        "whatever the claim says."
    )


class Extraction(BaseModel):
    """Facts the AI model reads from one document. It contains no decision."""

    readable: bool = Field(description="False if the key data cannot be read.")
    is_credit_note: bool
    vendor: str
    document_number: Optional[str] = Field(description="Invoice or receipt number.")
    document_date: Optional[str] = Field(description="Date as YYYY-MM-DD.")
    document_time: Optional[str] = Field(description="Time as HH:MM, 24h, if printed.")
    currency: str = Field(description="ISO code of the document total, e.g. EUR.")
    total: float = Field(
        description="Final total to pay including tax. Negative for a credit note."
    )
    total_eur: Optional[float] = Field(
        description="Total in EUR, only if EUR is printed on the document. Never convert."
    )
    line_items: list[LineItem]
    nights: Optional[int] = Field(description="Number of nights, for accommodation.")
    transport_type: TransportType
    is_client_meal: bool = Field(description="True if the meal was with a client.")
    client_name: Optional[str] = Field(
        description="Client name stated in the claim or the document, else null."
    )
    has_business_purpose: bool = Field(
        description="True if claim and document together show a clear business reason."
    )
    purpose_note: str = Field(description="One short sentence explaining the purpose flag.")
    matches_description: bool = Field(
        description="False if the document shows a different purchase than the claim."
    )
    mismatch_note: Optional[str] = Field(
        description="If matches_description is false, what differs. Otherwise null."
    )


class Decision(str, Enum):
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    MANUAL_REVIEW = "MANUAL_REVIEW"


class Result(BaseModel):
    id: int
    category: Category
    amount_eur: Decimal
    decision: Decision
    reasoning: str


class Claim(BaseModel):
    id: int
    employee: str
    submitted_date: str
    amount_eur: Decimal
    description: str
    document: str
