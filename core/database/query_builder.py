"""Safe, parameterized SQL and PDAL predicate builders with strict boundary validation."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from shapely import wkt as shapely_wkt

IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
ALLOWED_OPERATORS = frozenset({"=", "!=", ">", "<", ">=", "<=", "LIKE", "NOT LIKE"})
ALLOWED_POLYGON_TYPES = frozenset({"Polygon", "MultiPolygon"})
ALLOWED_LINE_TYPES = frozenset({"LineString", "MultiLineString"})


@dataclass(frozen=True)
class FilterRule:
    """Structured attribute filter predicate."""

    column: str
    operator: str
    value: str


@dataclass(frozen=True)
class SpatialFilter:
    """Structured spatial filter: bbox, polygon WKT, or buffered line WKT."""

    kind: str  # "bbox" | "polygon" | "line"
    coords: Optional[Tuple[float, float, float, float]] = None
    wkt: Optional[str] = None
    buffer_m: float = 10.0


def validate_identifier(name: str, label: str = "identifier") -> str:
    """Validate a PostgreSQL identifier against strict ASCII identifier rules."""
    if not isinstance(name, str) or not IDENTIFIER_RE.fullmatch(name.strip()):
        raise ValueError(
            f"Invalid {label}: {name!r}. "
            "Use only letters, digits, and underscores (starting with a letter or underscore, max 63 chars)."
        )
    return name.strip()


def quote_identifier(name: str, label: str = "identifier") -> str:
    """Validate and double-quote a PostgreSQL identifier."""
    safe = validate_identifier(name, label=label)
    return f'"{safe}"'


def validate_operator(operator: str) -> str:
    op = operator.strip().upper()
    if op not in ALLOWED_OPERATORS:
        raise ValueError(
            f"Unsupported operator: {operator!r}. Allowed: {sorted(ALLOWED_OPERATORS)}"
        )
    return op


def validate_wkt_geometry(wkt_text: str, allowed_types: Iterable[str]) -> str:
    """Parse and canonicalize a WKT geometry to prevent SQL injection."""
    if not isinstance(wkt_text, str) or not wkt_text.strip():
        raise ValueError("Spatial filter WKT cannot be empty.")
    try:
        geom = shapely_wkt.loads(wkt_text.strip())
    except Exception as exc:
        raise ValueError(f"Invalid spatial WKT geometry: {exc}") from exc

    if geom.is_empty:
        raise ValueError("Spatial filter geometry is empty.")
    allowed_set = set(allowed_types)
    if geom.geom_type not in allowed_set:
        raise ValueError(
            f"Unsupported spatial filter geometry type: {geom.geom_type}. "
            f"Expected one of {sorted(allowed_set)}."
        )
    return str(geom.wkt)


def validate_wkt_polygon(wkt_text: str) -> str:
    return validate_wkt_geometry(wkt_text, ALLOWED_POLYGON_TYPES)


def validate_wkt_line(wkt_text: str) -> str:
    return validate_wkt_geometry(wkt_text, ALLOWED_LINE_TYPES)


def _coerce_rule_value(raw_value: str, operator: str) -> Any:
    val = raw_value.strip()
    if operator in {"LIKE", "NOT LIKE"}:
        return val
    try:
        if val.isdigit() or (val.startswith("-") and val[1:].isdigit()):
            return int(val)
        return float(val)
    except ValueError:
        return val


def _format_pg_literal(value: Any) -> str:
    """Format a validated scalar into a safely escaped PostgreSQL SQL literal."""
    if isinstance(value, (int, float)):
        if not math.isfinite(float(value)):
            raise ValueError(f"Non-finite numeric literal: {value}")
        return str(value)
    text_val = str(value)
    escaped = text_val.replace("'", "''")
    return f"'{escaped}'"


def build_pointcloud_where_clause(
    rules: Sequence[FilterRule],
    allowed_columns: Optional[Iterable[str]] = None,
    spatial_wkt: Optional[str] = None,
    table_srid: int = 4326,
    spatial_filter: Optional[SpatialFilter] = None,
) -> Tuple[str, Dict[str, Any], str]:
    """Build both a parameterized SQLAlchemy WHERE clause and a safely escaped PDAL WHERE string.

    Returns:
        (sqlalchemy_where, bind_params, pdal_where_fragment) without leading `WHERE`.
    """
    allowed_set = {c.strip() for c in allowed_columns} if allowed_columns is not None else None
    srid = int(table_srid)
    if srid <= 0:
        raise ValueError(f"Invalid SRID: {table_srid}")

    sa_parts: List[str] = []
    pdal_parts: List[str] = []
    params: Dict[str, Any] = {}

    if spatial_filter is None and spatial_wkt and spatial_wkt.strip():
        spatial_filter = SpatialFilter(kind="polygon", wkt=spatial_wkt)

    if spatial_filter is not None:
        kind = spatial_filter.kind.lower()
        if kind == "bbox":
            if not spatial_filter.coords or len(spatial_filter.coords) != 4:
                raise ValueError("BBOX spatial filter requires 4 coordinates.")
            minx, miny, maxx, maxy = (float(v) for v in spatial_filter.coords)
            if not all(math.isfinite(v) for v in (minx, miny, maxx, maxy)):
                raise ValueError("BBOX coordinates must be finite numbers.")
            params.update({"minx": minx, "miny": miny, "maxx": maxx, "maxy": maxy})
            sa_geom = "ST_MakeEnvelope(:minx, :miny, :maxx, :maxy, 4326)"
            pdal_geom = f"ST_MakeEnvelope({minx!r}, {miny!r}, {maxx!r}, {maxy!r}, 4326)"
        elif kind == "polygon":
            canonical = validate_wkt_polygon(spatial_filter.wkt or "")
            params["spatial_wkt"] = canonical
            sa_geom = "ST_GeomFromText(:spatial_wkt, 4326)"
            pdal_geom = f"ST_GeomFromText({_format_pg_literal(canonical)}, 4326)"
        elif kind == "line":
            canonical = validate_wkt_line(spatial_filter.wkt or "")
            buf = float(spatial_filter.buffer_m)
            if not math.isfinite(buf) or buf <= 0:
                raise ValueError("Line buffer distance must be a positive finite number.")
            params["spatial_wkt"] = canonical
            params["buffer_m"] = buf
            sa_geom = "ST_Buffer(ST_GeomFromText(:spatial_wkt, 4326)::geography, :buffer_m)::geometry"
            pdal_geom = (
                f"ST_Buffer(ST_GeomFromText({_format_pg_literal(canonical)}, 4326)::geography, "
                f"{buf!r})::geometry"
            )
        else:
            raise ValueError(f"Unsupported spatial filter kind: {spatial_filter.kind!r}")

        sa_parts.append(
            f"ST_Intersects(ST_Transform(PC_EnvelopeGeometry(patch)::geometry, 4326), {sa_geom})"
        )
        pdal_parts.append(
            f"ST_Intersects(ST_Transform(PC_EnvelopeGeometry(patch)::geometry, 4326), {pdal_geom})"
        )

    for idx, rule in enumerate(rules):
        raw_val = rule.value.strip()
        if not raw_val:
            continue
        col = validate_identifier(rule.column, label="column name")
        if allowed_set is not None and col not in allowed_set:
            raise ValueError(f"Column {col!r} is not present in the target table.")
        op = validate_operator(rule.operator)
        coerced = _coerce_rule_value(raw_val, op)
        param_name = f"p_{idx}"
        params[param_name] = coerced
        quoted_col = quote_identifier(col, label="column name")
        sa_parts.append(f"{quoted_col} {op} :{param_name}")
        pdal_parts.append(f"{quoted_col} {op} {_format_pg_literal(coerced)}")

    return " AND ".join(sa_parts), params, " AND ".join(pdal_parts)
