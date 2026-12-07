"""Pydantic schemas for API payloads."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, ConfigDict


class CanonicalValueBase(BaseModel):
    dimension: str
    canonical_label: str
    description: Optional[str] = None
    attributes: dict[str, Any] | None = None


class CanonicalValueCreate(CanonicalValueBase):
    pass


class CanonicalValueRead(CanonicalValueBase):
    id: int

    model_config = ConfigDict(from_attributes=True)


class CompanyAliasRead(BaseModel):
    raw_value: str
    canonical_id: int
    canonical_label: str


class CompanyIdentityRead(BaseModel):
    canonical_id: int
    canonical_label: str
    linkedin_company_url: Optional[str] = None
    website_domain: Optional[str] = None
    lei: Optional[str] = None
    commercial_registration_number: Optional[str] = None
    registration_authority: Optional[str] = None
    wikidata_id: Optional[str] = None


class CanonicalValueUpdate(BaseModel):
    dimension: Optional[str] = None
    canonical_label: Optional[str] = None
    description: Optional[str] = None
    attributes: Optional[dict[str, Any]] = None


class RawValueRead(BaseModel):
    id: int
    dimension: str
    raw_text: str
    status: str
    proposed_canonical_id: Optional[int] = None

    model_config = ConfigDict(from_attributes=True)


class MatchCandidate(BaseModel):
    canonical_id: int
    canonical_label: str
    dimension: str
    description: Optional[str] = None
    score: float = Field(ge=0.0, le=1.0)


class MatchRequest(BaseModel):
    raw_text: str = Field(..., min_length=1)
    dimension: Optional[str] = None


class MatchResponse(BaseModel):
    raw_text: str
    dimension: str
    matches: List[MatchCandidate]


class SystemConfigRead(BaseModel):
    default_dimension: str
    match_threshold: float
    matcher_backend: str
    llm_mode: Literal["online", "offline"]
    llm_model: Optional[str]
    llm_api_base: Optional[str]
    top_k: int
    llm_api_key_set: bool


class SystemConfigUpdate(BaseModel):
    default_dimension: Optional[str] = None
    match_threshold: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    matcher_backend: Optional[Literal["lexical", "llm"]] = None
    llm_mode: Optional[Literal["online", "offline"]] = None
    llm_model: Optional[str] = None
    llm_api_base: Optional[str] = None
    top_k: Optional[int] = Field(default=None, ge=1, le=20)
    llm_api_key: Optional[str] = Field(default=None, min_length=4)


class SourceConnectionBase(BaseModel):
    name: str
    db_type: str
    host: str
    port: int = 5432
    database: str
    username: str
    options: Optional[str] = None


class SourceConnectionCreate(SourceConnectionBase):
    password: Optional[str] = Field(default=None, min_length=1)


class SourceConnectionRead(SourceConnectionBase):
    id: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class SourceConnectionUpdate(BaseModel):
    name: Optional[str] = None
    db_type: Optional[str] = None
    host: Optional[str] = None
    port: Optional[int] = Field(default=None, ge=1, le=65535)
    database: Optional[str] = None
    username: Optional[str] = None
    password: Optional[str] = Field(default=None, min_length=1)
    options: Optional[str] = None


class SourceConnectionTestPayload(BaseModel):
    name: Optional[str] = None
    db_type: str
    host: str
    port: int = Field(default=5432, ge=1, le=65535)
    database: str
    username: str
    password: Optional[str] = Field(default=None, min_length=1)
    options: Optional[str] = None


class SourceConnectionTestOverrides(SourceConnectionUpdate):
    pass


class SourceConnectionTestResult(BaseModel):
    success: bool
    message: str
    latency_ms: Optional[float] = None


class SourceTableMetadata(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    name: str
    schema_: Optional[str] = Field(default=None, alias="schema")
    type: Literal["table", "view"]


class SourceFieldMetadata(BaseModel):
    name: str
    data_type: Optional[str] = None
    nullable: Optional[bool] = None
    default: Optional[str] = None


class SourceFieldMappingBase(BaseModel):
    source_table: str
    source_field: str
    ref_dimension: str
    description: Optional[str] = None


class SourceFieldMappingCreate(SourceFieldMappingBase):
    pass


class SourceFieldMappingRead(SourceFieldMappingBase):
    id: int
    source_connection_id: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class SourceFieldMappingUpdate(BaseModel):
    source_table: Optional[str] = None
    source_field: Optional[str] = None
    ref_dimension: Optional[str] = None
    description: Optional[str] = None


class SourceSampleValue(BaseModel):
    raw_value: str
    occurrence_count: int = Field(default=1, ge=0)
    dimension: Optional[str] = None


class SourceSampleIngestRequest(BaseModel):
    source_table: str
    source_field: str
    values: List[SourceSampleValue]


class SourceSampleRead(BaseModel):
    id: int
    source_connection_id: int
    source_table: str
    source_field: str
    dimension: Optional[str]
    raw_value: str
    occurrence_count: int
    last_seen_at: datetime

    model_config = ConfigDict(from_attributes=True)


class UnmatchedValuePreview(BaseModel):
    raw_value: str
    occurrence_count: int
    suggestions: List[MatchCandidate]


class UnmatchedValueRecord(UnmatchedValuePreview):
    mapping_id: int
    source_table: str
    source_field: str
    ref_dimension: str


class MatchedValuePreview(BaseModel):
    raw_value: str
    occurrence_count: int
    canonical_label: str
    match_type: Literal["mapping", "similarity"]
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)


class FieldMatchStats(BaseModel):
    mapping_id: int
    source_table: str
    source_field: str
    ref_dimension: str
    total_values: int
    matched_values: int
    unmatched_values: int
    match_rate: float
    top_unmatched: List[UnmatchedValuePreview]
    top_matched: List[MatchedValuePreview]


class ValueMappingBase(BaseModel):
    source_table: str
    source_field: str
    raw_value: str
    canonical_id: int
    status: Optional[str] = Field(default="approved")
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    suggested_label: Optional[str] = None
    notes: Optional[str] = None


class ValueMappingCreate(ValueMappingBase):
    pass


class ValueMappingRead(ValueMappingBase):
    id: int
    source_connection_id: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ValueMappingUpdate(BaseModel):
    source_table: Optional[str] = None
    source_field: Optional[str] = None
    raw_value: Optional[str] = None
    canonical_id: Optional[int] = None
    status: Optional[str] = None
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    suggested_label: Optional[str] = None
    notes: Optional[str] = None


class ValueMappingClusterReview(BaseModel):
    cluster_id: str = Field(min_length=1, max_length=200)
    status: Literal["approved", "rejected"]


class ValueMappingClusterReviewResult(BaseModel):
    cluster_id: str
    status: Literal["approved", "rejected"]
    updated: int


class ValueMappingExpanded(ValueMappingRead):
    canonical_label: str
    ref_dimension: str


class ValueMappingImportResult(BaseModel):
    created: int
    updated: int
    errors: list[str]


class DimensionExtraFieldDefinition(BaseModel):
    key: str = Field(..., min_length=1)
    label: str = Field(..., min_length=1)
    description: Optional[str] = None
    data_type: str = Field(..., pattern="^(string|number|boolean)$")
    required: bool = False


class DimensionBase(BaseModel):
    code: str = Field(..., min_length=1)
    label: str = Field(..., min_length=1)
    description: Optional[str] = None
    extra_fields: List[DimensionExtraFieldDefinition] = Field(default_factory=list)


class DimensionCreate(DimensionBase):
    pass


class DimensionUpdate(BaseModel):
    label: Optional[str] = None
    description: Optional[str] = None
    extra_fields: Optional[List[DimensionExtraFieldDefinition]] = None


class DimensionRead(DimensionBase):
    id: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class DimensionRelationBase(BaseModel):
    label: str
    parent_dimension_code: str
    child_dimension_code: str
    description: Optional[str] = None


class DimensionRelationCreate(DimensionRelationBase):
    pass


class DimensionRelationUpdate(BaseModel):
    label: Optional[str] = None
    description: Optional[str] = None


class DimensionRelationRead(DimensionRelationBase):
    id: int
    parent_dimension: DimensionRead
    child_dimension: DimensionRead
    link_count: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class DimensionRelationLinkBase(BaseModel):
    parent_canonical_id: int
    child_canonical_id: int


class DimensionRelationLinkCreate(DimensionRelationLinkBase):
    pass


class DimensionRelationLinkRead(DimensionRelationLinkBase):
    id: int
    relation_id: int
    parent_label: str
    child_label: str
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ProposedDimension(BaseModel):
    code: str
    label: str


class BulkImportPreviewColumn(BaseModel):
    name: str
    sample: List[str]
    suggested_role: Optional[str] = None
    suggested_attribute_key: Optional[str] = None
    suggested_dimension: Optional[str] = None


class BulkImportDuplicateRecord(BaseModel):
    row_number: int
    dimension: str
    canonical_label: str
    existing_value: CanonicalValueRead
    incoming_description: Optional[str] = None
    incoming_attributes: Dict[str, Any] = Field(default_factory=dict)


class BulkImportPreview(BaseModel):
    columns: List[BulkImportPreviewColumn]
    suggested_dimension: Optional[str] = None
    proposed_dimension: Optional[ProposedDimension] = None
    available_sheets: List[str] = Field(default_factory=list)
    selected_sheet: Optional[str] = None
    duplicates: List[BulkImportDuplicateRecord] = Field(default_factory=list)


class BulkImportColumnMapping(BaseModel):
    label: Optional[str] = None
    dimension: Optional[str] = None
    description: Optional[str] = None
    attributes: Dict[str, str] = Field(default_factory=dict)
    default_dimension: Optional[str] = None
    dimension_definition: Optional[DimensionCreate] = None


class BulkImportResult(BaseModel):
    created: List[CanonicalValueRead]
    updated: List[CanonicalValueRead] = Field(default_factory=list)
    duplicates: List[BulkImportDuplicateRecord] = Field(default_factory=list)
    errors: List[str]


class AgentHarmonizeRequest(BaseModel):
    raw_text: Optional[str] = None
    values: List[str] = Field(default_factory=list)
    dimension: Optional[str] = None
    max_steps: Optional[int] = Field(default=None, ge=1, le=20)
    source_connection_id: Optional[int] = None
    source_table: Optional[str] = None
    source_field: Optional[str] = None


class AgentToolCall(BaseModel):
    name: str
    arguments: Dict[str, Any] = Field(default_factory=dict)


class AgentStep(BaseModel):
    index: int
    tool: str
    arguments: Dict[str, Any] = Field(default_factory=dict)
    observation: Optional[Any] = None


class AgentRunResult(BaseModel):
    raw_text: str
    dimension: str
    status: Literal["completed", "incomplete", "error", "interrupted"]
    summary: Optional[str] = None
    steps: List[AgentStep] = Field(default_factory=list)
    suggested_canonical_id: Optional[int] = None
    error: Optional[str] = None
    thread_id: Optional[str] = None
    pending_interrupt: Optional[Dict[str, Any]] = None


class AgentResumeRequest(BaseModel):
    thread_id: str
    approved: bool = True


class CopilotRequest(BaseModel):
    question: str


class CopilotResult(BaseModel):
    status: Literal["completed", "incomplete", "error", "interrupted"]
    summary: Optional[str] = None
    observations: Dict[str, Any] = Field(default_factory=dict)
    proposals: List[Dict[str, Any]] = Field(default_factory=list)
    executed: List[Dict[str, Any]] = Field(default_factory=list)
    error: Optional[str] = None
    thread_id: Optional[str] = None
    pending_interrupt: Optional[Dict[str, Any]] = None


class AnalyticsRequest(BaseModel):
    question: str


class AnalyticsResult(BaseModel):
    status: Literal["completed", "incomplete", "error"]
    summary: Optional[str] = None
    sql: Optional[str] = None
    rows: List[Dict[str, Any]] = Field(default_factory=list)
    error: Optional[str] = None


class AgentToolInfo(BaseModel):
    name: str
    description: str
    parameters: Dict[str, Any] = Field(default_factory=dict)
    scope: Optional[str] = None


class MasterEntityBase(BaseModel):
    code: str = Field(..., min_length=1, pattern=r"^[A-Za-z0-9_-]+$")
    label: str = Field(..., min_length=1)
    description: Optional[str] = None
    attribute_schema: List[Dict[str, Any]] = Field(default_factory=list)
    match_fields: List[str] = Field(default_factory=list)
    match_threshold: float = Field(default=0.95, ge=0.0, le=1.0)
    survivorship_rules: Dict[str, Literal["master_wins", "source_priority", "newest", "fill_nulls", "incoming_wins"]] = Field(default_factory=dict)
    quality_rules: List[Dict[str, Any]] = Field(default_factory=list)


class MasterEntityCreate(MasterEntityBase):
    pass


class MasterEntityUpdate(BaseModel):
    label: Optional[str] = Field(default=None, min_length=1)
    description: Optional[str] = None
    attribute_schema: Optional[List[Dict[str, Any]]] = None
    match_fields: Optional[List[str]] = None
    match_threshold: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    survivorship_rules: Optional[Dict[str, Literal["master_wins", "source_priority", "newest", "fill_nulls", "incoming_wins"]]] = None
    quality_rules: Optional[List[Dict[str, Any]]] = None


class MasterEntityRead(MasterEntityBase):
    id: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class MasterRecordCreate(BaseModel):
    entity_code: str = Field(..., min_length=1)
    attributes: Dict[str, Any] = Field(default_factory=dict)


class MasterRecordUpdate(BaseModel):
    attributes: Dict[str, Any]


class MasterRecordRead(BaseModel):
    id: int
    entity_code: str
    attributes: Dict[str, Any]
    status: Literal["active", "merged"]
    merged_into_id: Optional[int] = None
    version: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class SourceRecordInput(BaseModel):
    source_pk: str = Field(..., min_length=1, max_length=500)
    payload: Dict[str, Any]
    source_priority: int = 0
    source_updated_at: Optional[datetime] = None


class SourceRecordIngest(BaseModel):
    source_connection_id: int = Field(..., gt=0)
    entity_code: str = Field(..., min_length=1)
    source_table: str = Field(..., min_length=1, max_length=500)
    records: List[SourceRecordInput] = Field(..., min_length=1, max_length=1000)


class SourceRecordRead(BaseModel):
    id: int
    source_connection_id: int
    entity_code: str
    source_table: str
    source_pk: str
    payload: Dict[str, Any]
    master_record_id: Optional[int] = None
    proposed_master_record_id: Optional[int] = None
    status: str
    confidence: Optional[float] = None
    source_priority: int
    source_updated_at: Optional[datetime] = None
    notes: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class SourceRecordIngestResult(BaseModel):
    created: int
    updated: int
    records: List[SourceRecordRead]


class MDMCandidate(BaseModel):
    master_record_id: int
    attributes: Dict[str, Any]
    score: float = Field(ge=0.0, le=1.0)


class MDMSuggestionResponse(BaseModel):
    source_record_id: int
    entity_code: str
    candidates: List[MDMCandidate]


class SourceRecordApprove(BaseModel):
    master_record_id: Optional[int] = Field(default=None, gt=0)


class MasterRecordMerge(BaseModel):
    survivor_id: int = Field(..., gt=0)


class MasterRecordLinkCreate(BaseModel):
    parent_id: int = Field(..., gt=0)
    child_id: int = Field(..., gt=0)
    relation_type: str = Field(default="parent_of", min_length=1, max_length=100)


class MasterRecordLinkRead(MasterRecordLinkCreate):
    id: int
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class MasterRecordQuality(BaseModel):
    record: MasterRecordRead
    score: float
    violations: List[str]


class EntityQualityReport(BaseModel):
    entity_code: str
    total_records: int
    compliant_records: int
    average_score: float
    records: List[MasterRecordQuality]


class MDMAgentRequest(BaseModel):
    source_record_id: int = Field(..., gt=0)
    max_steps: Optional[int] = Field(default=None, ge=1, le=20)


class ApiTokenCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    actor_type: Literal["human", "agent", "service"] = "agent"
    scopes: List[str] = Field(default_factory=lambda: ["read"])
    expires_days: Optional[int] = Field(default=None, ge=1, le=3650)


class ApiTokenRead(BaseModel):
    id: int
    name: str
    token_prefix: str
    actor_type: str
    scopes: List[str]
    active: bool
    expires_at: Optional[datetime] = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ApiTokenCreated(ApiTokenRead):
    token: str


class PrincipalRead(BaseModel):
    name: str
    actor_type: str
    scopes: List[str]


class AuditEventRead(BaseModel):
    id: int
    actor_type: str
    actor_id: str
    action: str
    resource_type: Optional[str] = None
    resource_id: Optional[str] = None
    detail: Dict[str, Any] = Field(default_factory=dict)
    run_id: Optional[str] = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class AgentRunRead(BaseModel):
    id: int
    thread_id: str
    mode: str
    principal: str
    status: str
    input: Dict[str, Any] = Field(default_factory=dict)
    result: Dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class CanonicalImportRow(BaseModel):
    dimension: str = Field(..., min_length=1)
    canonical_label: str = Field(..., min_length=1)
    description: Optional[str] = None
    attributes: Dict[str, Any] = Field(default_factory=dict)


class CanonicalImportRequest(BaseModel):
    rows: List[CanonicalImportRow] = Field(..., min_length=1, max_length=5000)
    duplicate_strategy: Literal["skip", "update"] = "skip"


class ValueMappingImportRow(BaseModel):
    source_connection_id: Optional[int] = Field(default=None, gt=0)
    source_table: str = Field(..., min_length=1, max_length=500)
    source_field: str = Field(..., min_length=1, max_length=500)
    raw_value: str = Field(..., min_length=1, max_length=2000)
    canonical_id: int = Field(..., gt=0)
    status: Literal["approved", "pending", "rejected"] = "approved"
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    suggested_label: Optional[str] = None
    notes: Optional[str] = None


class ValueMappingImportRequest(BaseModel):
    default_connection_id: Optional[int] = Field(default=None, gt=0)
    rows: List[ValueMappingImportRow] = Field(..., min_length=1, max_length=5000)
