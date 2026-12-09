from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator
from datetime import date as date_type, datetime
from typing import Optional, List
from enum import Enum

class UserRole(str, Enum):
    DONOR = "donor"
    RECIPIENT = "recipient"
    VOLUNTEER = "volunteer"
    DRIVER = "driver"
    DISPATCHER = "dispatcher"
    ADMIN = "admin"

class FoodCategory(str, Enum):
    PRODUCE = "produce"
    PREPARED = "prepared"
    PACKAGED = "packaged"
    BAKERY = "bakery"
    WATER = "water"
    FRUIT = "fruit"
    LEFTOVERS = "leftovers"

class UserCreate(BaseModel):
    name: str
    email: EmailStr
    password: str
    role: UserRole
    phone: Optional[str] = None
    address: Optional[str] = None


class UserRegisterRequest(BaseModel):
    name: str
    email: EmailStr
    password: str
    role: str
    referral_code: Optional[str] = None
    approval_code: Optional[str] = None


class ApprovalCodeGenerateRequest(BaseModel):
    community_id: int
    school_code: str
    quantity: int = 50


class AdminUserCommunityUpdate(BaseModel):
    community_id: Optional[int] = None


class JoinCommunityRequest(BaseModel):
    approval_code: str


class CommunityPrivateMapUpdate(BaseModel):
    private_map_enabled: Optional[bool] = None
    hide_from_public: Optional[bool] = None


class UserLoginRequest(BaseModel):
    email: EmailStr
    password: str


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ResetPasswordRequest(BaseModel):
    email: EmailStr
    code: str
    new_password: str

class UserResponse(BaseModel):
    id: int
    name: str
    email: str
    role: UserRole
    phone: Optional[str] = None
    address: Optional[str] = None
    coords_lat: Optional[float] = None
    coords_lng: Optional[float] = None
    created_at: datetime

    class Config:
        from_attributes = True

class FoodResourceCreate(BaseModel):
    title: str
    description: Optional[str] = None
    category: FoodCategory
    qty: float
    unit: str
    perishability: str
    expiration_date: Optional[datetime] = None
    pickup_window_start: Optional[datetime] = None
    pickup_window_end: Optional[datetime] = None
    address: str
    coords_lat: Optional[float] = None
    coords_lng: Optional[float] = None
    images: Optional[List[str]] = None
    community_id: Optional[int] = None

    @field_validator("coords_lat")
    @classmethod
    def _validate_lat(cls, v: Optional[float]) -> Optional[float]:
        if v is not None and not (-90.0 <= float(v) <= 90.0):
            raise ValueError("coords_lat must be between -90 and 90")
        return v

    @field_validator("coords_lng")
    @classmethod
    def _validate_lng(cls, v: Optional[float]) -> Optional[float]:
        if v is not None and not (-180.0 <= float(v) <= 180.0):
            raise ValueError("coords_lng must be between -180 and 180")
        return v

    @field_validator("qty")
    @classmethod
    def _validate_qty(cls, v: float) -> float:
        if v is None or float(v) <= 0:
            raise ValueError("qty must be greater than 0")
        return v

class FoodResourceResponse(BaseModel):
    id: int
    title: str
    description: Optional[str] = None
    category: FoodCategory
    qty: float
    unit: str
    perishability: str
    expiration_date: Optional[datetime] = None
    date_label_type: Optional[str] = None
    status: str
    address: str
    coords_lat: Optional[float] = None
    coords_lng: Optional[float] = None
    community_id: Optional[int] = None
    urgency_score: Optional[int] = 0
    created_at: datetime
    verification_status: Optional[str] = None
    is_refrigerated: Optional[bool] = False
    is_frozen: Optional[bool] = False
    safety_checklist_passed: Optional[bool] = False
    packaging_condition: Optional[str] = "unknown"
    allergens: Optional[str] = None
    contamination_warning: Optional[str] = None
    dietary_tags: Optional[str] = None
    ingredients_list: Optional[str] = None
    donor: UserResponse

    class Config:
        from_attributes = True

class ConsumptionLogCreate(BaseModel):
    food_resource_id: Optional[int] = None
    food_name: str
    category: FoodCategory
    qty_consumed: float
    unit: str
    consumption_date: Optional[datetime] = None
    source_type: str
    waste_amount: Optional[float] = 0.0
    notes: Optional[str] = None

class ConsumptionLogResponse(BaseModel):
    id: int
    food_name: str
    category: FoodCategory
    qty_consumed: float
    unit: str
    consumption_date: datetime
    source_type: str
    waste_amount: float
    notes: Optional[str] = None

    class Config:
        from_attributes = True

class PerishabilityLevel(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"

class DistributionCenterCreate(BaseModel):
    name: str
    description: Optional[str] = None
    address: str
    coords_lat: float
    coords_lng: float
    phone: Optional[str] = None
    hours: Optional[str] = None
    eligibility: Optional[str] = None
    languages: Optional[str] = None
    availability: Optional[str] = None
    website: Optional[str] = None
    social_media: Optional[str] = None
    coverage_areas: Optional[str] = None
    provider_types: Optional[str] = None  # JSON array string
    logo_url: Optional[str] = None

class DistributionCenterResponse(BaseModel):
    id: int
    owner_id: int
    name: str
    description: Optional[str] = None
    address: str
    coords_lat: float
    coords_lng: float
    phone: Optional[str] = None
    hours: Optional[str] = None
    eligibility: Optional[str] = None
    languages: Optional[str] = None
    availability: Optional[str] = None
    website: Optional[str] = None
    social_media: Optional[str] = None
    coverage_areas: Optional[str] = None
    provider_types: Optional[str] = None
    logo_url: Optional[str] = None
    is_active: bool
    created_at: datetime
    private_map_enabled: Optional[bool] = False
    hide_from_public: Optional[bool] = False
    # Trust signals. The Providers page reads school_partner/partner_badge to
    # tag schools, and the trust-badge admin page seeds its editor from them:
    # left out, every center looks badge-less there and saving one clears it.
    verified_by_aglf: Optional[bool] = False
    school_partner: Optional[bool] = False
    partner_badge: Optional[str] = None
    partner_since: Optional[datetime] = None

    class Config:
        from_attributes = True

class CenterInventoryCreate(BaseModel):
    name: str
    description: Optional[str] = None
    category: FoodCategory
    quantity: float
    unit: str
    perishability: Optional[PerishabilityLevel] = None
    expiration_date: Optional[datetime] = None
    images: Optional[List[str]] = None

class CenterInventoryUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    quantity: Optional[float] = None
    unit: Optional[str] = None
    perishability: Optional[PerishabilityLevel] = None
    expiration_date: Optional[datetime] = None
    is_available: Optional[bool] = None
    images: Optional[List[str]] = None

class CenterInventoryResponse(BaseModel):
    id: int
    center_id: int
    name: str
    description: Optional[str] = None
    category: FoodCategory
    quantity: float
    unit: str
    perishability: Optional[PerishabilityLevel] = None
    expiration_date: Optional[datetime] = None
    images: Optional[List[str]] = None
    is_available: bool
    created_at: datetime
    updated_at: datetime
    listing_id: Optional[int] = None

    class Config:
        from_attributes = True

class DistributionCenterWithInventory(DistributionCenterResponse):
    inventory: List[CenterInventoryResponse] = []

    class Config:
        from_attributes = True

# ---- Impact data entry (admin) ----
# Upper bounds catch typos (an extra few zeros) without limiting real use.
MAX_IMPACT_POUNDS = 10_000_000
MAX_IMPACT_PEOPLE = 1_000_000


def _clean_optional_text(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    value = value.strip()
    return value or None


class ImpactEntryCreate(BaseModel):
    """An organization entry (organization set) or a community entry
    (community_id set), never both."""
    date: date_type
    organization: Optional[str] = Field(default=None, max_length=255)
    food_saved_from_waste_lb: float = Field(default=0, ge=0, le=MAX_IMPACT_POUNDS)
    food_donated_lb: float = Field(default=0, ge=0, le=MAX_IMPACT_POUNDS)
    community_id: Optional[int] = Field(default=None, ge=1)
    families_helped: int = Field(default=0, ge=0, le=MAX_IMPACT_PEOPLE)
    school_staff_helped: int = Field(default=0, ge=0, le=MAX_IMPACT_PEOPLE)
    food_given_lb: float = Field(default=0, ge=0, le=MAX_IMPACT_POUNDS)
    notes: Optional[str] = Field(default=None, max_length=2000)

    _strip = field_validator("organization", "notes")(_clean_optional_text)

    @model_validator(mode="after")
    def _one_kind(self):
        if bool(self.organization) == bool(self.community_id):
            raise ValueError("Choose either an organization or a community")
        return self


class ImpactEntryUpdate(BaseModel):
    """Partial update; only fields that belong to the row's kind are allowed
    (enforced by the endpoint)."""
    date: Optional[date_type] = None
    organization: Optional[str] = Field(default=None, max_length=255)
    food_saved_from_waste_lb: Optional[float] = Field(default=None, ge=0, le=MAX_IMPACT_POUNDS)
    food_donated_lb: Optional[float] = Field(default=None, ge=0, le=MAX_IMPACT_POUNDS)
    community_id: Optional[int] = Field(default=None, ge=1)
    families_helped: Optional[int] = Field(default=None, ge=0, le=MAX_IMPACT_PEOPLE)
    school_staff_helped: Optional[int] = Field(default=None, ge=0, le=MAX_IMPACT_PEOPLE)
    food_given_lb: Optional[float] = Field(default=None, ge=0, le=MAX_IMPACT_POUNDS)
    notes: Optional[str] = Field(default=None, max_length=2000)

    _strip = field_validator("organization", "notes")(_clean_optional_text)
