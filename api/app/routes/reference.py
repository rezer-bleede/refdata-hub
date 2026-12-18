"""Reference data endpoints."""

from __future__ import annotations

import io
import json
import logging
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import pandas as pd
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Response,
    UploadFile,
    status,
)
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased
from sqlalchemy.sql import func
from sqlmodel import Session, select

from ..database import get_session
from ..matcher import SemanticMatcher
from ..models import (
    CanonicalValue,
    Dimension,
    DimensionRelation,
    DimensionRelationLink,
    RawValue,
    SystemConfig,
    ValueMapping,
)
from ..schemas import (
    BulkImportColumnMapping,
    BulkImportDuplicateRecord,
    BulkImportPreview,
    BulkImportPreviewColumn,
    BulkImportResult,
    CanonicalValueCreate,
    CanonicalValueRead,
    CanonicalValueUpdate,
    CanonicalImportRequest,
    CompanyAliasRead,
    CompanyIdentityRead,
    DimensionCreate,
    DimensionRead,
    DimensionRelationCreate,
    DimensionRelationLinkCreate,
    DimensionRelationLinkRead,
    DimensionRelationRead,
    DimensionRelationUpdate,
    DimensionUpdate,
    MatchRequest,
    MatchResponse,
    ProposedDimension,
)
from ..services.dimensions import (
    build_schema_lookup,
    dimension_to_read_model,
    ensure_dimension_can_be_removed,
    relation_to_read_model,
    remove_links_for_canonical,
    require_dimension,
    validate_attributes,
    validate_extra_fields,
)
from ..services.audit import record_event
from ..services.auth import Principal, get_principal, require_llm_access

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/reference", tags=["reference"])

DIMENSION_COLUMN_KEYS = {
    "dimension",
    "dimension_code",
    "dimensionid",
    "dimension_name",
    "dimension_label",
    "dim",
    "domain",
    "category",
}
LABEL_COLUMN_KEYS = {
    "canonical_label",
    "canonical_value",
    "canonical_name",
    "label",
    "name",
    "value",
    "canonical",
    "canonicalvalue",
}
DESCRIPTION_COLUMN_KEYS = {
    "canonical_description",
    "long_description",
    "description",
    "detail",
    "details",
    "notes",
    "note",
    "summary",
    "comment",
}


def _normalise(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.strip().lower()).strip("_")


@dataclass(slots=True)
class LoadedTable:
    dataframe: pd.DataFrame
    available_sheets: list[str]
    selected_sheet: str | None


@dataclass(slots=True)
class ImportPlan:
    label_column: str
    dimension_column: str | None
    description_column: str | None
    attribute_mapping: dict[str, str]
    optional_columns: set[str]
    default_dimension: str | None
    dimension_definition: DimensionCreate | None


@dataclass(slots=True)
class PreparedRow:
    row_number: int
    dimension_code: str
    canonical_label: str
    description: str | None
    attributes: dict[str, Any]


def _looks_numeric(value: str | None) -> bool:
    if value is None:
        return False
    try:
        float(value)
    except (TypeError, ValueError):
        return False
    return True


def _build_header_names(header: pd.Series) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    for index, value in enumerate(header.tolist()):
        text = _safe_str(value)
        if not text:
            text = f"column_{index + 1}"
        if text in seen:
            suffix = 2
            candidate = f"{text}_{suffix}"
            while candidate in seen:
                suffix += 1
                candidate = f"{text}_{suffix}"
            text = candidate
        seen.add(text)
        names.append(text)
    return names


def _find_header_row(dataframe: pd.DataFrame) -> int | None:
    if dataframe.empty:
        return None

    sanitised: list[list[str | None]] = [
        [_safe_str(value) for value in dataframe.iloc[row_index].tolist()]
        for row_index in range(len(dataframe.index))
    ]

    best_index: int | None = None
    best_score = float("-inf")
    column_count = len(dataframe.columns)

    for row_index, values in enumerate(sanitised):
        non_empty = [value for value in values if value]
        if len(non_empty) < 2:
            continue

        subsequent_rows = sanitised[row_index + 1 :]
        data_rows = sum(1 for row in subsequent_rows if any(row))
        if data_rows == 0:
            continue

        alpha_count = sum(1 for value in non_empty if any(char.isalpha() for char in value))
        alpha_ratio = alpha_count / len(non_empty)
        unique_ratio = len(set(non_empty)) / len(non_empty)
        numeric_like = sum(1 for value in non_empty if _looks_numeric(value))
        coverage_ratio = len(non_empty) / column_count if column_count else 0.0

        score = (
            data_rows * 5
            + len(non_empty) * 5
            + alpha_ratio * 40
            + unique_ratio * 10
            + coverage_ratio * 10
            - numeric_like * 3
        )

        if score > best_score:
            best_score = score
            best_index = row_index

    return best_index


def _extract_tabular_region(dataframe: pd.DataFrame) -> pd.DataFrame | None:
    if dataframe.empty:
        return None

    trimmed = dataframe.copy()
    trimmed = trimmed.dropna(axis=1, how="all")
    trimmed = trimmed.dropna(how="all")
    if trimmed.empty:
        return None

    trimmed = trimmed.reset_index(drop=True)
    header_index = _find_header_row(trimmed)
    if header_index is None:
        return None

    table = trimmed.iloc[header_index:].reset_index(drop=True)
    header = _build_header_names(table.iloc[0])
    data = table.iloc[1:].reset_index(drop=True)
    data.columns = header
    data = data.dropna(how="all")
    data = data.dropna(axis=1, how="all")
    data = data.reset_index(drop=True)

    if data.empty:
        return None

    return data


def _score_dataframe(dataframe: pd.DataFrame | None) -> float:
    if dataframe is None or dataframe.empty:
        return float("-inf")
    row_count = len(dataframe.index)
    column_count = len(dataframe.columns)
    populated_cells = int(dataframe.count().sum())
    return row_count * 1000 + column_count * 10 + populated_cells


def _load_dataframe(
    buffer: bytes, filename: str | None, sheet: str | None = None
) -> LoadedTable:
    if not buffer:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file is empty.",
        )

    extension = (Path(filename or "").suffix or "").lower()
    logger.debug(
        "Attempting to parse uploaded table",
        extra={"filename": filename, "extension": extension, "size_bytes": len(buffer)},
    )

    selected_sheet: str | None = None
    available_sheets: list[str] = []

    if extension in {".xls", ".xlsx"}:
        try:
            excel_file = pd.ExcelFile(io.BytesIO(buffer))
        except ValueError as exc:  # pragma: no cover - defensive guard
            logger.exception("Failed to parse Excel payload", exc_info=exc)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Unable to parse Excel file. Ensure the workbook includes a tabular sheet.",
            ) from exc

        available_sheets = list(excel_file.sheet_names)

        if sheet and sheet not in available_sheets:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Sheet '{sheet}' not found in uploaded workbook.",
            )

        selected_frame: pd.DataFrame | None = None
        best_score = float("-inf")

        target_sheets = [sheet] if sheet else excel_file.sheet_names

        for sheet_name in target_sheets:
            raw_sheet = excel_file.parse(sheet_name, header=None, dtype=object)
            candidate = _extract_tabular_region(raw_sheet)
            score = _score_dataframe(candidate)
            if score > best_score:
                best_score = score
                selected_frame = candidate
                selected_sheet = sheet_name

        if selected_frame is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Unable to locate a data table within the uploaded Excel file. "
                    "Ensure one of the sheets contains a header row followed by data rows."
                ),
            )

        logger.debug(
            "Selected Excel sheet for import",
            extra={
                "filename": filename,
                "sheet": selected_sheet,
                "row_count": len(selected_frame.index),
                "column_count": len(selected_frame.columns),
            },
        )
        df = selected_frame
    else:
        selected_frame: pd.DataFrame | None = None
        selected_separator: str | None = None
        best_score = float("-inf")

        for separator in [None, ",", ";", "\t", "|"]:
            stream = io.BytesIO(buffer)
            try:
                candidate_raw = pd.read_csv(
                    stream,
                    sep=separator,
                    engine="python",
                    header=None,
                    dtype=object,
                    skip_blank_lines=False,
                )
            except Exception:  # pragma: no cover - pandas raises numerous subclasses
                continue

            candidate = _extract_tabular_region(candidate_raw)
            score = _score_dataframe(candidate)
            if score > best_score:
                best_score = score
                selected_frame = candidate
                selected_separator = separator if separator is not None else "auto"

        if selected_frame is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Unable to parse uploaded file. Provide a CSV or Excel sheet "
                    "with a header row describing each column."
                ),
            )

        logger.debug(
            "Selected delimited payload for import",
            extra={
                "filename": filename,
                "separator": selected_separator,
                "row_count": len(selected_frame.index),
                "column_count": len(selected_frame.columns),
            },
        )
        df = selected_frame

    df = df.dropna(how="all")
    df = df.dropna(axis=1, how="all")
    if df.empty:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded table does not contain any data rows.",
        )

    df.columns = [str(column) for column in df.columns]
    logger.debug(
        "Parsed uploaded table",
        extra={"row_count": len(df.index), "column_count": len(df.columns)},
    )
    return LoadedTable(
        dataframe=df,
        available_sheets=available_sheets,
        selected_sheet=selected_sheet,
    )


def _identify_columns(columns: list[str]) -> dict[str, str | None]:
    normalised_map = {_normalise(column): column for column in columns}
    dimension_column = next(
        (normalised_map[key] for key in DIMENSION_COLUMN_KEYS if key in normalised_map),
        None,
    )
    label_column = next(
        (normalised_map[key] for key in LABEL_COLUMN_KEYS if key in normalised_map),
        None,
    )
    description_column = next(
        (
            normalised_map[key]
            for key in DESCRIPTION_COLUMN_KEYS
            if key in normalised_map
        ),
        None,
    )
    return {
        "dimension": dimension_column,
        "label": label_column,
        "description": description_column,
    }


def _collect_samples(dataframe: pd.DataFrame, column: str, limit: int = 5) -> list[str]:
    samples: list[str] = []
    for value in dataframe[column].tolist():
        text = _safe_str(value)
        if not text:
            continue
        samples.append(text)
        if len(samples) >= limit:
            break
    return samples


def _parse_bool(value: str | None) -> bool:
    if value is None:
        return False
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_duplicate_strategy(value: str | None) -> str | None:
    if value is None:
        return None
    normalised = value.strip().lower()
    if normalised in {"skip", "update"}:
        return normalised
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Duplicate handling must be 'skip' or 'update'.",
    )


def _resolve_import_plan(
    dataframe: pd.DataFrame,
    column_map: dict[str, str | None],
    mapping_payload: BulkImportColumnMapping | None,
    dimension_hint: str | None,
) -> ImportPlan:
    label_column = (
        mapping_payload.label if mapping_payload and mapping_payload.label else column_map.get("label")
    )
    if not label_column:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Select which column represents the canonical label before importing.",
        )

    dimension_column = (
        mapping_payload.dimension
        if mapping_payload and mapping_payload.dimension
        else column_map.get("dimension")
    )

    description_column = (
        mapping_payload.description
        if mapping_payload and mapping_payload.description
        else column_map.get("description")
    )

    referenced_columns = [label_column]
    if dimension_column:
        referenced_columns.append(dimension_column)
    if description_column:
        referenced_columns.append(description_column)

    attribute_mapping: dict[str, str] = {}
    if mapping_payload and mapping_payload.attributes:
        attribute_mapping = dict(mapping_payload.attributes)
        referenced_columns.extend(attribute_mapping.values())

    missing_columns = {
        column for column in referenced_columns if column and column not in dataframe.columns
    }
    if missing_columns:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Column mapping references unknown headers: "
                + ", ".join(sorted(missing_columns))
            ),
        )

    if attribute_mapping:
        optional_columns: set[str] = set()
    else:
        optional_columns = {
            column
            for column in dataframe.columns
            if column not in {dimension_column, label_column, description_column}
        }

    default_dimension = None
    if mapping_payload and mapping_payload.default_dimension:
        default_dimension = mapping_payload.default_dimension.strip() or None
    elif dimension_hint:
        default_dimension = dimension_hint.strip() or None

    return ImportPlan(
        label_column=label_column,
        dimension_column=dimension_column,
        description_column=description_column,
        attribute_mapping=attribute_mapping,
        optional_columns=optional_columns,
        default_dimension=default_dimension,
        dimension_definition=mapping_payload.dimension_definition if mapping_payload else None,
    )


def _prepare_import_rows(
    session: Session,
    dataframe: pd.DataFrame,
    plan: ImportPlan,
    persist_new_dimensions: bool,
) -> tuple[
    list[PreparedRow],
    list[str],
    list[BulkImportDuplicateRecord],
    dict[str, Dimension | None],
    dict[tuple[str, str], CanonicalValue],
    set[str],
]:
    errors: list[str] = []
    prepared_rows: list[PreparedRow] = []
    dimension_cache: dict[str, Dimension | None] = {}
    pending_dimension_codes: set[str] = set()

    def resolve_dimension(code: str) -> Dimension | None:
        if code in dimension_cache:
            return dimension_cache[code]
        try:
            dimension = require_dimension(session, code)
            dimension_cache[code] = dimension
            return dimension
        except HTTPException:
            definition = plan.dimension_definition
            if definition and definition.code == code:
                if persist_new_dimensions:
                    dimension = _create_dimension_inline(session, definition)
                else:
                    extra_schema = validate_extra_fields(definition.extra_fields)
                    dimension = Dimension(
                        code=definition.code,
                        label=definition.label,
                        description=definition.description,
                        extra_schema=extra_schema,
                    )
                dimension_cache[code] = dimension
                pending_dimension_codes.add(code)
                return dimension
            dimension_cache[code] = None
            return None

    for row_number, row in enumerate(
        dataframe.to_dict(orient="records"), start=2
    ):
        label_value = _safe_str(row.get(plan.label_column))
        if not label_value:
            errors.append(f"Row {row_number}: Missing canonical label; skipping entry.")
            continue

        if plan.dimension_column:
            dimension_value = _safe_str(row.get(plan.dimension_column)) or plan.default_dimension
        else:
            dimension_value = plan.default_dimension

        if not dimension_value:
            errors.append(
                f"Row {row_number}: Missing dimension and no default provided; skipping entry."
            )
            continue

        dimension_model = resolve_dimension(dimension_value)
        if not dimension_model:
            errors.append(
                f"Row {row_number}: Dimension '{dimension_value}' does not exist."
            )
            continue

        description_value = (
            _safe_str(row.get(plan.description_column)) if plan.description_column else None
        )

        if plan.attribute_mapping:
            attribute_payload = {
                key: row.get(column)
                for key, column in plan.attribute_mapping.items()
            }
        else:
            attribute_payload = {column: row.get(column) for column in plan.optional_columns}

        try:
            attributes = validate_attributes(dimension_model, attribute_payload)
        except HTTPException as exc:
            errors.append(f"Row {row_number}: {exc.detail}")
            continue

        prepared_rows.append(
            PreparedRow(
                row_number=row_number,
                dimension_code=dimension_model.code,
                canonical_label=label_value,
                description=description_value,
                attributes=attributes,
            )
        )

    dimension_to_labels: dict[str, set[str]] = defaultdict(set)
    for row in prepared_rows:
        dimension_to_labels[row.dimension_code].add(row.canonical_label)

    existing_lookup: dict[tuple[str, str], CanonicalValue] = {}
    for dimension_code, labels in dimension_to_labels.items():
        if not labels:
            continue
        statement = select(CanonicalValue).where(
            (CanonicalValue.dimension == dimension_code)
            & (CanonicalValue.canonical_label.in_(list(labels)))
        )
        for canonical in session.exec(statement).all():
            existing_lookup[(dimension_code, canonical.canonical_label)] = canonical

    duplicates: list[BulkImportDuplicateRecord] = []
    for row in prepared_rows:
        key = (row.dimension_code, row.canonical_label)
        canonical = existing_lookup.get(key)
        if not canonical:
            continue
        duplicates.append(
            BulkImportDuplicateRecord(
                row_number=row.row_number,
                dimension=row.dimension_code,
                canonical_label=row.canonical_label,
                existing_value=CanonicalValueRead.model_validate(canonical),
                incoming_description=row.description,
                incoming_attributes=row.attributes,
            )
        )

    return (
        prepared_rows,
        errors,
        duplicates,
        dimension_cache,
        existing_lookup,
        pending_dimension_codes,
    )


def _ensure_dimensions_persisted(
    session: Session,
    plan: ImportPlan,
    dimension_cache: dict[str, Dimension | None],
    pending_dimension_codes: set[str],
) -> None:
    if not pending_dimension_codes:
        return

    definition = plan.dimension_definition
    if not definition:
        return

    for code in list(pending_dimension_codes):
        if code != definition.code:
            continue
        dimension = _create_dimension_inline(session, definition)
        dimension_cache[code] = dimension
        pending_dimension_codes.remove(code)
def _create_dimension_inline(session: Session, payload: DimensionCreate) -> Dimension:
    extra_schema = validate_extra_fields(payload.extra_fields)
    dimension = Dimension(
        code=payload.code,
        label=payload.label,
        description=payload.description,
        extra_schema=extra_schema,
    )

    session.add(dimension)
    try:
        session.commit()
    except IntegrityError as exc:  # pragma: no cover - defensive guard
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Dimension '{payload.code}' already exists.",
        ) from exc

    session.refresh(dimension)
    logger.info(
        "Created dimension during bulk import",
        extra={"dimension": dimension.code},
    )
    return dimension


def _suggest_dimension(
    dataframe: pd.DataFrame,
    column_map: dict[str, str | None],
    dimensions: dict[str, Dimension],
    dimension_hint: str | None,
) -> str | None:
    if dimension_hint:
        return dimension_hint

    if len(dimensions) == 1 and not column_map.get("dimension"):
        return next(iter(dimensions.keys()))

    dimension_column = column_map.get("dimension")
    if dimension_column:
        values = {
            value
            for value in (
                _safe_str(item) for item in dataframe[dimension_column].tolist()
            )
            if value
        }
        if len(values) == 1:
            candidate = next(iter(values))
            if candidate in dimensions:
                return candidate
    return None


def _propose_dimension(
    dataframe: pd.DataFrame,
    column_map: dict[str, str | None],
    dimensions: dict[str, Dimension],
    filename: str,
) -> ProposedDimension | None:
    if not dataframe.columns.tolist():
        return None

    base = Path(filename or "new_dimension").stem or "new_dimension"
    label_column = column_map.get("label") or dataframe.columns.tolist()[0]
    if label_column:
        base = _normalise(label_column) or base

    candidate = base or "new_dimension"
    candidate = re.sub(r"[^a-z0-9]+", "_", candidate.lower()).strip("_") or "new_dimension"

    unique_candidate = candidate
    suffix = 2
    while unique_candidate in dimensions:
        unique_candidate = f"{candidate}_{suffix}"
        suffix += 1

    label_guess = label_column.title() if label_column else "New Dimension"
    return ProposedDimension(code=unique_candidate, label=label_guess)


def _build_preview(
    dataframe: pd.DataFrame,
    session: Session,
    dimension_hint: str | None,
    filename: str,
) -> BulkImportPreview:
    column_map = _identify_columns(list(dataframe.columns))
    dimension_records = session.exec(select(Dimension)).all()
    dimension_lookup = {dimension.code: dimension for dimension in dimension_records}
    attribute_lookups = {
        dimension.code: build_schema_lookup(dimension.extra_schema)
        for dimension in dimension_records
    }

    preview_columns: list[BulkImportPreviewColumn] = []
    for column in dataframe.columns:
        normalised = _normalise(column)
        suggested_role: str | None = None
        suggested_attribute_key: str | None = None
        suggested_dimension: str | None = None

        if column_map.get("label") == column:
            suggested_role = "label"
        elif column_map.get("dimension") == column:
            suggested_role = "dimension"
        elif column_map.get("description") == column:
            suggested_role = "description"
        else:
            for dimension_code, lookup in attribute_lookups.items():
                schema = lookup.get(normalised)
                if schema:
                    suggested_role = "attribute"
                    suggested_attribute_key = schema.get("key")
                    suggested_dimension = dimension_code
                    break

        if not suggested_role:
            if "name" in normalised or "label" in normalised:
                suggested_role = "label"
            elif "description" in normalised or "note" in normalised:
                suggested_role = "description"
            elif "dimension" in normalised or "domain" in normalised:
                suggested_role = "dimension"

        preview_columns.append(
            BulkImportPreviewColumn(
                name=column,
                sample=_collect_samples(dataframe, column),
                suggested_role=suggested_role,
                suggested_attribute_key=suggested_attribute_key,
                suggested_dimension=suggested_dimension,
            )
        )

    suggested_dimension = _suggest_dimension(
        dataframe, column_map, dimension_lookup, dimension_hint
    )
    proposed_dimension = None
    if not suggested_dimension:
        proposed_dimension = _propose_dimension(
            dataframe, column_map, dimension_lookup, filename
        )

    return BulkImportPreview(
        columns=preview_columns,
        suggested_dimension=suggested_dimension,
        proposed_dimension=proposed_dimension,
    )


def _safe_str(value: Any) -> str | None:
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except TypeError:
        pass
    text = str(value).strip()
    return text or None


@router.get("/canonical", response_model=list[CanonicalValueRead])
def list_canonical_values(
    limit: Optional[int] = Query(default=None, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_session),
) -> list[CanonicalValue]:
    """Return all canonical values ordered by dimension and label."""

    statement = select(CanonicalValue).order_by(
        CanonicalValue.dimension, CanonicalValue.canonical_label
    )
    if offset:
        statement = statement.offset(offset)
    if limit is not None:
        statement = statement.limit(limit)
    results = session.exec(statement).all()
    logger.debug("Canonical values requested", extra={"count": len(results)})
    return results


@router.get("/company-aliases", response_model=list[CompanyAliasRead])
def list_company_aliases(session: Session = Depends(get_session)) -> list[CompanyAliasRead]:
    """Publish approved aliases for the company dimension to downstream consumers."""

    rows = session.exec(
        select(ValueMapping.raw_value, CanonicalValue.id, CanonicalValue.canonical_label)
        .join(CanonicalValue, CanonicalValue.id == ValueMapping.canonical_id)
        .where(CanonicalValue.dimension == "company", ValueMapping.status == "approved")
        .order_by(ValueMapping.raw_value)
    ).all()
    return [
        CompanyAliasRead(raw_value=raw, canonical_id=canonical_id, canonical_label=label)
        for raw, canonical_id, label in rows
    ]


@router.get("/company-identities", response_model=list[CompanyIdentityRead])
def list_company_identities(session: Session = Depends(get_session)) -> list[CompanyIdentityRead]:
    """Publish curated, structured identifiers for canonical companies."""

    values = session.exec(
        select(CanonicalValue)
        .where(CanonicalValue.dimension == "company")
        .order_by(CanonicalValue.canonical_label)
    ).all()
    identity_fields = (
        "linkedin_company_url",
        "website_domain",
        "lei",
        "commercial_registration_number",
        "registration_authority",
        "wikidata_id",
    )
    return [
        CompanyIdentityRead(
            canonical_id=value.id or 0,
            canonical_label=value.canonical_label,
            **{
                key: attribute.strip()
                for key in identity_fields
                if isinstance((attribute := value.attributes.get(key)), str) and attribute.strip()
            },
        )
        for value in values
    ]


@router.post(
    "/canonical/import/preview",
    response_model=BulkImportPreview,
    status_code=status.HTTP_200_OK,
)
async def preview_canonical_import(
    session: Session = Depends(get_session),
    dimension: str | None = Form(default=None),
    file: UploadFile | None = File(default=None),
    inline_text: str | None = Form(default=None),
    sheet: str | None = Form(default=None),
    mapping: str | None = Form(default=None),
) -> BulkImportPreview:
    if not file and not inline_text:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Provide a CSV/Excel file or paste tabular text to preview.",
        )

    filename = file.filename if file else "pasted.csv"
    if file:
        payload_bytes = await file.read()
    else:
        payload_bytes = inline_text.encode("utf-8") if inline_text else b""

    loaded = _load_dataframe(payload_bytes, filename, sheet)

    mapping_payload: BulkImportColumnMapping | None = None
    if mapping:
        try:
            mapping_payload = BulkImportColumnMapping.model_validate_json(mapping)
        except ValidationError as exc:
            logger.warning("Invalid column mapping supplied for preview", exc_info=exc)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid column mapping payload provided.",
            ) from exc

    column_map = _identify_columns(list(loaded.dataframe.columns))
    preview = _build_preview(loaded.dataframe, session, dimension, filename)

    duplicates: list[BulkImportDuplicateRecord] = []
    if mapping_payload:
        plan = _resolve_import_plan(loaded.dataframe, column_map, mapping_payload, dimension)
        _, _, duplicates, _, _, _ = _prepare_import_rows(
            session,
            loaded.dataframe,
            plan,
            persist_new_dimensions=False,
        )

    preview = preview.model_copy(
        update={
            "available_sheets": loaded.available_sheets,
            "selected_sheet": loaded.selected_sheet,
            "duplicates": duplicates,
        }
    )
    logger.debug(
        "Generated bulk import preview",
        extra={
            "filename": filename,
            "columns": [column.name for column in preview.columns],
            "suggested_dimension": preview.suggested_dimension,
        },
    )
    return preview


@router.post(
    "/canonical",
    response_model=CanonicalValueRead,
    status_code=status.HTTP_201_CREATED,
)
def create_canonical_value(
    payload: CanonicalValueCreate, session: Session = Depends(get_session)
) -> CanonicalValue:
    """Create and persist a canonical value."""

    dimension = require_dimension(session, payload.dimension)
    attributes = validate_attributes(dimension, payload.attributes)

    canonical = CanonicalValue(
        dimension=dimension.code,
        canonical_label=payload.canonical_label,
        description=payload.description,
        attributes=attributes,
    )
    session.add(canonical)
    session.commit()
    session.refresh(canonical)
    return canonical


@router.put("/canonical/{canonical_id}", response_model=CanonicalValueRead)
def update_canonical_value(
    canonical_id: int,
    payload: CanonicalValueUpdate,
    session: Session = Depends(get_session),
) -> CanonicalValue:
    """Update an existing canonical value."""

    canonical = session.get(CanonicalValue, canonical_id)
    if not canonical:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Canonical value not found"
        )

    target_dimension_code = payload.dimension or canonical.dimension
    dimension = require_dimension(session, target_dimension_code)

    if payload.attributes is not None:
        attributes = validate_attributes(dimension, payload.attributes)
    else:
        attributes = validate_attributes(dimension, canonical.attributes)

    data = payload.model_dump(exclude_unset=True, exclude={"attributes"})
    for key, value in data.items():
        setattr(canonical, key, value)

    canonical.attributes = attributes
    canonical.dimension = dimension.code

    session.add(canonical)
    session.commit()
    session.refresh(canonical)
    return canonical


@router.delete("/canonical/{canonical_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_canonical_value(
    canonical_id: int,
    session: Session = Depends(get_session),
    principal: Principal = Depends(get_principal),
) -> Response:
    """Remove a canonical value."""

    canonical = session.get(CanonicalValue, canonical_id)
    if not canonical:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Canonical value not found"
        )

    label = canonical.canonical_label
    dimension = canonical.dimension
    remove_links_for_canonical(session, canonical_id)
    session.delete(canonical)
    session.commit()
    record_event(
        session,
        principal,
        "canonical.delete",
        resource_type="canonical_value",
        resource_id=canonical_id,
        detail={"canonical_label": label, "dimension": dimension},
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/propose", response_model=MatchResponse, dependencies=[Depends(require_llm_access)])
def propose_match(
    payload: MatchRequest, session: Session = Depends(get_session)
) -> MatchResponse:
    """Score canonical matches for a raw value and persist the raw record."""

    config = session.exec(select(SystemConfig)).first()
    if not config:
        raise HTTPException(status_code=500, detail="System configuration missing")

    if payload.dimension:
        dimension = require_dimension(session, payload.dimension)
    else:
        dimension = require_dimension(session, config.default_dimension)

    dimension_code = dimension.code

    canonical_values = session.exec(
        select(CanonicalValue).where(CanonicalValue.dimension == dimension_code)
    ).all()

    if not canonical_values and dimension_code != config.default_dimension:
        fallback_dimension = require_dimension(session, config.default_dimension)
        canonical_values = session.exec(
            select(CanonicalValue).where(
                CanonicalValue.dimension == fallback_dimension.code
            )
        ).all()
        dimension_code = fallback_dimension.code

    normalised_raw = payload.raw_text.strip().lower()

    if not canonical_values:
        direct_match = session.exec(
            select(CanonicalValue).where(
                func.lower(CanonicalValue.canonical_label) == normalised_raw
            )
        ).all()

        if direct_match:
            dimension_code = direct_match[0].dimension
            canonical_values = session.exec(
                select(CanonicalValue).where(
                    CanonicalValue.dimension == dimension_code
                )
            ).all()

    if not canonical_values:
        richest_dimension = session.exec(
            select(CanonicalValue.dimension)
                .group_by(CanonicalValue.dimension)
                .order_by(func.count(CanonicalValue.id).desc())
        ).first()

        dimension_value = None
        if isinstance(richest_dimension, tuple):
            dimension_value = richest_dimension[0]
        elif isinstance(richest_dimension, str):
            dimension_value = richest_dimension

        if dimension_value:
            dimension_code = dimension_value
            canonical_values = session.exec(
                select(CanonicalValue).where(
                    CanonicalValue.dimension == dimension_code
                )
            ).all()

    matcher = SemanticMatcher(config=config, canonical_values=canonical_values)
    ranked = matcher.rank(payload.raw_text)
    filtered = [match for match in ranked if match.score >= config.match_threshold]

    raw = RawValue(
        dimension=dimension_code,
        raw_text=payload.raw_text,
        status="suggested" if filtered else "pending",
        proposed_canonical_id=filtered[0].canonical_id if filtered else None,
    )
    session.add(raw)
    session.commit()
    session.refresh(raw)

    return MatchResponse(
        raw_text=payload.raw_text, dimension=dimension_code, matches=filtered
    )


@router.get("/dimensions", response_model=list[DimensionRead])
def list_dimensions(session: Session = Depends(get_session)) -> list[DimensionRead]:
    dimensions = session.exec(select(Dimension).order_by(Dimension.label)).all()
    logger.debug("Dimensions requested", extra={"count": len(dimensions)})
    return [dimension_to_read_model(dimension) for dimension in dimensions]


@router.post("/dimensions", response_model=DimensionRead, status_code=status.HTTP_201_CREATED)
def create_dimension(
    payload: DimensionCreate, session: Session = Depends(get_session)
) -> DimensionRead:
    extra_schema = validate_extra_fields(payload.extra_fields)
    dimension = Dimension(
        code=payload.code,
        label=payload.label,
        description=payload.description,
        extra_schema=extra_schema,
    )

    session.add(dimension)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Dimension '{payload.code}' already exists.",
        ) from exc

    session.refresh(dimension)
    return dimension_to_read_model(dimension)


@router.put("/dimensions/{code}", response_model=DimensionRead)
def update_dimension(
    code: str, payload: DimensionUpdate, session: Session = Depends(get_session)
) -> DimensionRead:
    dimension = require_dimension(session, code)
    data = payload.model_dump(exclude_unset=True)

    if "extra_fields" in data:
        dimension.extra_schema = validate_extra_fields(data.pop("extra_fields"))

    for key, value in data.items():
        setattr(dimension, key, value)

    dimension.touch()
    session.add(dimension)
    session.commit()
    session.refresh(dimension)
    return dimension_to_read_model(dimension)


@router.delete("/dimensions/{code}", status_code=status.HTTP_204_NO_CONTENT)
def delete_dimension(
    code: str,
    session: Session = Depends(get_session),
    principal: Principal = Depends(get_principal),
) -> Response:
    dimension = require_dimension(session, code)
    ensure_dimension_can_be_removed(session, code)
    session.delete(dimension)
    session.commit()
    record_event(
        session,
        principal,
        "dimension.delete",
        resource_type="dimension",
        resource_id=code,
        detail={"code": code},
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/dimension-relations",
    response_model=list[DimensionRelationRead],
)
def list_dimension_relations(
    session: Session = Depends(get_session),
) -> list[DimensionRelationRead]:
    relations = session.exec(select(DimensionRelation)).all()
    dimensions = session.exec(select(Dimension)).all()
    dimension_map = {dimension.code: dimension for dimension in dimensions}

    payloads: list[DimensionRelationRead] = []
    for relation in relations:
        parent = dimension_map.get(relation.parent_dimension_code)
        child = dimension_map.get(relation.child_dimension_code)
        if not parent or not child:
            logger.warning(
                "Dimension relation has orphaned references",
                extra={"relation_id": relation.id},
            )
            continue
        link_count = session.exec(
            select(func.count()).where(
                DimensionRelationLink.relation_id == relation.id
            )
        ).one()[0]
        payloads.append(
            relation_to_read_model(relation, parent=parent, child=child, link_count=link_count)
        )

    logger.debug(
        "Dimension relations requested", extra={"count": len(payloads)}
    )
    return payloads


@router.post(
    "/dimension-relations",
    response_model=DimensionRelationRead,
    status_code=status.HTTP_201_CREATED,
)
def create_dimension_relation(
    payload: DimensionRelationCreate, session: Session = Depends(get_session)
) -> DimensionRelationRead:
    parent = require_dimension(session, payload.parent_dimension_code)
    child = require_dimension(session, payload.child_dimension_code)

    if parent.code == child.code:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Parent and child dimensions must be different.",
        )

    relation = DimensionRelation(
        label=payload.label,
        parent_dimension_code=parent.code,
        child_dimension_code=child.code,
        description=payload.description,
    )
    session.add(relation)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A relation with the same label already exists for these dimensions.",
        ) from exc

    session.refresh(relation)
    return relation_to_read_model(relation, parent=parent, child=child, link_count=0)


@router.put(
    "/dimension-relations/{relation_id}",
    response_model=DimensionRelationRead,
)
def update_dimension_relation(
    relation_id: int,
    payload: DimensionRelationUpdate,
    session: Session = Depends(get_session),
) -> DimensionRelationRead:
    relation = session.get(DimensionRelation, relation_id)
    if not relation:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Dimension relation not found"
        )

    data = payload.model_dump(exclude_unset=True)
    for key, value in data.items():
        setattr(relation, key, value)
    relation.touch()
    session.add(relation)
    session.commit()
    session.refresh(relation)

    parent = require_dimension(session, relation.parent_dimension_code)
    child = require_dimension(session, relation.child_dimension_code)
    link_count = session.exec(
        select(func.count()).where(DimensionRelationLink.relation_id == relation.id)
    ).one()[0]

    return relation_to_read_model(relation, parent=parent, child=child, link_count=link_count)


@router.delete(
    "/dimension-relations/{relation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_dimension_relation(
    relation_id: int, session: Session = Depends(get_session)
) -> Response:
    relation = session.get(DimensionRelation, relation_id)
    if not relation:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Dimension relation not found"
        )

    links = session.exec(
        select(DimensionRelationLink).where(DimensionRelationLink.relation_id == relation_id)
    ).all()
    for link in links:
        session.delete(link)

    session.delete(relation)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/dimension-relations/{relation_id}/links",
    response_model=list[DimensionRelationLinkRead],
)
def list_dimension_relation_links(
    relation_id: int, session: Session = Depends(get_session)
) -> list[DimensionRelationLinkRead]:
    relation = session.get(DimensionRelation, relation_id)
    if not relation:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Dimension relation not found"
        )

    parent_alias = aliased(CanonicalValue)
    child_alias = aliased(CanonicalValue)
    statement = (
        select(
            DimensionRelationLink,
            parent_alias.canonical_label,
            child_alias.canonical_label,
        )
        .join(parent_alias, parent_alias.id == DimensionRelationLink.parent_canonical_id)
        .join(child_alias, child_alias.id == DimensionRelationLink.child_canonical_id)
        .where(DimensionRelationLink.relation_id == relation_id)
        .order_by(parent_alias.canonical_label, child_alias.canonical_label)
    )

    results = session.exec(statement).all()
    payloads = [
        DimensionRelationLinkRead(
            id=link.id,
            relation_id=link.relation_id,
            parent_canonical_id=link.parent_canonical_id,
            child_canonical_id=link.child_canonical_id,
            parent_label=parent_label,
            child_label=child_label,
            created_at=link.created_at,
            updated_at=link.updated_at,
        )
        for link, parent_label, child_label in results
    ]

    logger.debug(
        "Dimension relation links requested",
        extra={"relation_id": relation_id, "count": len(payloads)},
    )
    return payloads


@router.post(
    "/dimension-relations/{relation_id}/links",
    response_model=DimensionRelationLinkRead,
    status_code=status.HTTP_201_CREATED,
)
def create_dimension_relation_link(
    relation_id: int,
    payload: DimensionRelationLinkCreate,
    session: Session = Depends(get_session),
) -> DimensionRelationLinkRead:
    relation = session.get(DimensionRelation, relation_id)
    if not relation:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Dimension relation not found"
        )

    parent = session.get(CanonicalValue, payload.parent_canonical_id)
    child = session.get(CanonicalValue, payload.child_canonical_id)
    if not parent or not child:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid canonical identifiers supplied.",
        )

    if parent.dimension != relation.parent_dimension_code:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Parent canonical value does not belong to the parent dimension.",
        )

    if child.dimension != relation.child_dimension_code:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Child canonical value does not belong to the child dimension.",
        )

    existing = session.exec(
        select(DimensionRelationLink)
        .where(DimensionRelationLink.relation_id == relation_id)
        .where(DimensionRelationLink.parent_canonical_id == payload.parent_canonical_id)
        .where(DimensionRelationLink.child_canonical_id == payload.child_canonical_id)
    ).first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This link already exists for the selected relation.",
        )

    link = DimensionRelationLink(
        relation_id=relation_id,
        parent_canonical_id=payload.parent_canonical_id,
        child_canonical_id=payload.child_canonical_id,
    )
    session.add(link)
    session.commit()
    session.refresh(link)

    return DimensionRelationLinkRead(
        id=link.id,
        relation_id=link.relation_id,
        parent_canonical_id=link.parent_canonical_id,
        child_canonical_id=link.child_canonical_id,
        parent_label=parent.canonical_label,
        child_label=child.canonical_label,
        created_at=link.created_at,
        updated_at=link.updated_at,
    )


@router.delete(
    "/dimension-relations/{relation_id}/links/{link_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_dimension_relation_link(
    relation_id: int,
    link_id: int,
    session: Session = Depends(get_session),
) -> Response:
    link = session.get(DimensionRelationLink, link_id)
    if not link or link.relation_id != relation_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Relation link not found"
        )

    session.delete(link)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/canonical/import",
    response_model=BulkImportResult,
    status_code=status.HTTP_201_CREATED,
)
async def import_canonical_values(
    session: Session = Depends(get_session),
    dimension: str | None = Form(default=None),
    file: UploadFile | None = File(default=None),
    inline_text: str | None = Form(default=None),
    mapping: str | None = Form(default=None),
    sheet: str | None = Form(default=None),
    dry_run: str | None = Form(default=None),
    duplicate_strategy: str | None = Form(default=None),
) -> BulkImportResult:
    if not file and not inline_text:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Provide a CSV/Excel file or paste tabular text to import.",
        )

    filename = file.filename if file else "pasted.csv"
    if file:
        payload_bytes = await file.read()
    else:
        payload_bytes = inline_text.encode("utf-8")

    logger.info(
        "Bulk canonical import received",
        extra={
            "filename": filename,
            "bytes": len(payload_bytes),
            "provided_dimension": dimension,
            "has_file": bool(file),
            "has_inline_text": bool(inline_text and inline_text.strip()),
            "sheet": sheet,
        },
    )

    loaded = _load_dataframe(payload_bytes, filename, sheet)

    mapping_payload: BulkImportColumnMapping | None = None
    if mapping:
        try:
            mapping_payload = BulkImportColumnMapping.model_validate_json(mapping)
        except ValidationError as exc:
            logger.warning("Invalid column mapping supplied", exc_info=exc)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid column mapping payload provided.",
            ) from exc

    column_map = _identify_columns(list(loaded.dataframe.columns))
    logger.debug(
        "Detected import columns",
        extra={
            "dimension_column": column_map.get("dimension"),
            "label_column": column_map.get("label"),
            "description_column": column_map.get("description"),
        },
    )

    plan = _resolve_import_plan(loaded.dataframe, column_map, mapping_payload, dimension)
    (
        prepared_rows,
        validation_errors,
        duplicates,
        dimension_cache,
        existing_lookup,
        pending_dimension_codes,
    ) = _prepare_import_rows(
        session,
        loaded.dataframe,
        plan,
        persist_new_dimensions=False,
    )

    dry_run_requested = _parse_bool(dry_run)
    duplicate_mode = _parse_duplicate_strategy(duplicate_strategy)

    if dry_run_requested:
        logger.info(
            "Bulk canonical import dry run",
            extra={
                "rows": len(prepared_rows),
                "duplicates": len(duplicates),
                "errors": len(validation_errors),
            },
        )
        return BulkImportResult(
            created=[],
            updated=[],
            duplicates=duplicates,
            errors=validation_errors,
        )

    if duplicates and not duplicate_mode:
        logger.info(
            "Bulk canonical import awaiting duplicate resolution",
            extra={"duplicates": len(duplicates)},
        )
        return BulkImportResult(
            created=[],
            updated=[],
            duplicates=duplicates,
            errors=validation_errors,
        )

    created: list[CanonicalValueRead] = []
    updated: list[CanonicalValueRead] = []
    errors: list[str] = list(validation_errors)

    _ensure_dimensions_persisted(session, plan, dimension_cache, pending_dimension_codes)

    for row in prepared_rows:
        dimension_model = dimension_cache.get(row.dimension_code)
        if not dimension_model:
            errors.append(
                f"Row {row.row_number}: Dimension '{row.dimension_code}' does not exist."
            )
            continue

        key = (row.dimension_code, row.canonical_label)
        existing = existing_lookup.get(key)

        if existing:
            if duplicate_mode == "skip":
                errors.append(
                    f"Row {row.row_number}: Skipped existing canonical value "
                    f"'{row.canonical_label}'."
                )
                continue
            if duplicate_mode == "update":
                if row.description is not None:
                    existing.description = row.description
                if row.attributes:
                    merged = dict(existing.attributes or {})
                    merged.update(row.attributes)
                    existing.attributes = merged
                elif existing.attributes is None:
                    existing.attributes = {}
                session.add(existing)
                session.commit()
                session.refresh(existing)
                updated.append(CanonicalValueRead.model_validate(existing))
                continue

        canonical = CanonicalValue(
            dimension=row.dimension_code,
            canonical_label=row.canonical_label,
            description=row.description,
            attributes=row.attributes,
        )

        session.add(canonical)
        try:
            session.commit()
        except IntegrityError as exc:  # pragma: no cover - depends on DB constraints
            session.rollback()
            errors.append(
                f"Row {row.row_number}: Unable to persist canonical value ({exc.orig})."
            )
            continue

        session.refresh(canonical)
        created.append(CanonicalValueRead.model_validate(canonical))

    logger.info(
        "Bulk canonical import processed",
        extra={
            "created": len(created),
            "updated": len(updated),
            "errors": len(errors),
        },
    )
    return BulkImportResult(
        created=created,
        updated=updated,
        duplicates=[],
        errors=errors,
    )


@router.post(
    "/canonical/import-json",
    response_model=BulkImportResult,
    status_code=status.HTTP_201_CREATED,
)
def import_canonical_json(
    payload: CanonicalImportRequest, session: Session = Depends(get_session)
) -> BulkImportResult:
    """Bulk import canonical values from a JSON row array."""

    created: list[CanonicalValueRead] = []
    updated: list[CanonicalValueRead] = []
    duplicates: list[BulkImportDuplicateRecord] = []
    errors: list[str] = []

    for index, row in enumerate(payload.rows, start=1):
        try:
            dimension = require_dimension(session, row.dimension)
            attributes = validate_attributes(dimension, row.attributes)
        except HTTPException as exc:
            errors.append(f"Row {index}: {exc.detail}")
            continue

        existing = session.exec(
            select(CanonicalValue).where(
                CanonicalValue.dimension == dimension.code,
                CanonicalValue.canonical_label == row.canonical_label,
            )
        ).first()
        if existing:
            if payload.duplicate_strategy == "update":
                if row.description is not None:
                    existing.description = row.description
                existing.attributes = attributes
                session.add(existing)
                updated.append(CanonicalValueRead.model_validate(existing))
            else:
                duplicates.append(
                    BulkImportDuplicateRecord(
                        row_number=index,
                        dimension=dimension.code,
                        canonical_label=row.canonical_label,
                        existing_value=CanonicalValueRead.model_validate(existing),
                        incoming_description=row.description,
                        incoming_attributes=attributes,
                    )
                )
            continue

        canonical = CanonicalValue(
            dimension=dimension.code,
            canonical_label=row.canonical_label,
            description=row.description,
            attributes=attributes,
        )
        session.add(canonical)
        session.flush()
        created.append(CanonicalValueRead.model_validate(canonical))

    session.commit()
    return BulkImportResult(
        created=created, updated=updated, duplicates=duplicates, errors=errors
    )
