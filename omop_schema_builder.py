import json
import os
from typing import Dict, List, Optional

TYPE_MAP = {
    "INTEGER": "integer",
    "SMALLINT": "integer",
    "BIGINT": "integer",
    "INT": "integer",
    "SERIAL": "integer",
    "BIGSERIAL": "integer",
    "NUMERIC": "number",
    "DECIMAL": "number",
    "FLOAT": "number",
    "DOUBLE": "number",
    "REAL": "number",
    "TEXT": "string",
    "VARCHAR": "string",
    "CHAR": "string",
    "DATE": "string",
    "TIMESTAMP": "string",
    "TIMESTAMPTZ": "string",
    "DATETIME": "string",
    "BOOLEAN": "boolean",
    "BOOL": "boolean",
    "JSON": "object",
    "JSONB": "object",
    "BLOB": "string",
    "BYTEA": "string",
}

TEMPLATE = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "type": "object",
    "additionalProperties": False,
}


def normalize_type(db_type: str) -> str:
    key = db_type.upper()
    for k, v in TYPE_MAP.items():
        if key.startswith(k):
            return v
    return "string"


def extract_length(db_type: str) -> Optional[int]:
    db_type = db_type.upper().strip()
    if "(" in db_type and db_type.endswith(")"):
        try:
            inner = db_type.split("(", 1)[1][:-1]
            n = int(inner.split(",")[0].strip())
            return n
        except Exception:
            return None
    return None


def connect_engine(db_url: str):
    from sqlalchemy import create_engine

    return create_engine(db_url)


def reflect_columns(engine, schema: Optional[str], table: str):
    from sqlalchemy import text

    params = {}
    schema_filter = ""
    if schema:
        schema_filter = "AND table_schema = :schema"
        params["schema"] = schema
    q = text(
        f"""
        SELECT
          column_name,
          data_type,
          udt_name,
          is_nullable,
          character_maximum_length
        FROM information_schema.columns
        WHERE table_name = :table
        {schema_filter}
        ORDER BY ordinal_position
        """
    )
    params["table"] = table
    with engine.connect() as conn:
        rows = conn.execute(q, params).fetchall()

    pk_cols = set()
    try:
        q_pk = text(
            """
            SELECT kcu.column_name
            FROM information_schema.table_constraints tc
            JOIN information_schema.key_column_usage kcu
              ON tc.constraint_name = kcu.constraint_name
             AND tc.table_schema   = kcu.table_schema
             AND tc.table_name     = kcu.table_name
            WHERE tc.constraint_type = 'PRIMARY KEY'
              AND tc.table_name = :table
            """
            + (" AND tc.table_schema = :schema" if schema else "")
        )
        with engine.connect() as conn:
            for r in conn.execute(q_pk, params):
                pk_cols.add(r[0])
    except Exception:
        pass

    cols = []
    for r in rows:
        name, data_type, udt_name, is_nullable, char_len = r
        dbt = (udt_name or data_type or "").upper()
        jtype = normalize_type(dbt)
        max_len = char_len or extract_length(dbt)
        cols.append(
            {
                "name": name,
                "db_type": dbt,
                "json_type": jtype,
                "nullable": (is_nullable == "YES"),
                "maxLength": int(max_len) if max_len else None,
                "primary_key": name in pk_cols,
            }
        )
    return cols


def get_small_domain_enum(
    engine,
    domain_id: str,
    include_nonstandard: bool = False,
    limit: Optional[int] = None,
):
    from sqlalchemy import text

    if domain_id is None:
        return None
    standard_filter = "" if include_nonstandard else "AND c.standard_concept = 'S'"
    q = text(
        f"""
        SELECT c.concept_id, c.concept_name
        FROM athena_concept c
        WHERE c.domain_id = :domain_id
          AND c.invalid_reason IS NULL
          {standard_filter}
        ORDER BY c.concept_id
        """
    )
    with engine.connect() as conn:
        res = [
            f"{r[1]} [{r[0]}]"
            for r in conn.execute(q, {"domain_id": domain_id}).fetchall()
        ]
    if limit and len(res) > limit:
        return None
    return res


def guess_domain(table: str, column: str, engine=None):
    """
    Guess the domain for a concept_id column by fuzzy matching against available domains.
    Falls back to hardcoded mappings for common cases.
    """
    col = column.lower()
    if not col.endswith("_concept_id"):
        return None

    base = col[: -len("_concept_id")]

    # Special case: *_type or *_type_concept is always Type Concept
    if base.endswith("_type") or base == "type":
        return "Type Concept"

    # Try to query available domains and fuzzy match
    if engine:
        from sqlalchemy import text

        try:
            with engine.connect() as conn:
                # Get all available domains
                domains = conn.execute(
                    text(
                        "SELECT DISTINCT domain_id FROM athena_domain ORDER BY domain_id"
                    )
                ).fetchall()

                domain_list = [d[0] for d in domains]

                # Fuzzy matching: look for domains containing the base keyword
                base_upper = base.upper()
                for domain in domain_list:
                    domain_upper = domain.upper()
                    # Direct match or base is contained in domain name
                    if base_upper == domain_upper or base_upper in domain_upper:
                        return domain
                    # Handle common variations (e.g., "visit_detail" -> "Visit")
                    if base_upper.replace("_", " ") in domain_upper:
                        return domain

                # Try matching against domain name with underscores removed
                base_clean = base.replace("_", "")
                for domain in domain_list:
                    domain_clean = domain.replace(" ", "").upper()
                    if base_clean.upper() in domain_clean:
                        return domain
        except Exception:
            pass  # Fall through to hardcoded mappings

    # Fallback: hardcoded mappings for common cases
    simple_mappings = {
        "gender": "Gender",
        "race": "Race",
        "ethnicity": "Ethnicity",
        "condition": "Condition",
        "drug": "Drug",
        "procedure": "Procedure",
        "measurement": "Measurement",
        "observation": "Observation",
        "device": "Device",
        "specimen": "Specimen",
        "visit": "Visit",
        "visit_detail": "Visit",
        "domain": "Domain",
        "cause": "Condition",  # cause of death is a condition
    }

    return simple_mappings.get(base, None)


def build_table_schema(
    engine,
    table: str,
    schema: Optional[str],
    small_enum_domains: Optional[set] = None,
    small_enum_max_size: int = 1000,
    table_level_meta: Optional[Dict] = None,
    field_concept_map: Optional[Dict[str, int]] = None,
    required_only: bool = False,
):
    cols = reflect_columns(engine, schema, table)
    properties = {}
    required = []
    small_enum_domains = small_enum_domains or set()
    for c in cols:
        # Skip nullable columns if required_only is True
        if required_only and c["nullable"]:
            continue
            
        prop = {
            "type": (
                c["json_type"] if c["nullable"] is False else [c["json_type"], "null"]
            ),
            "description": f"{c['db_type']}",
        }
        if c["json_type"] == "string":
            if "TIMESTAMP" in c["db_type"]:
                prop["format"] = "date-time"
            elif c["db_type"].startswith("DATE"):
                prop["format"] = "date"
            if c["maxLength"]:
                prop["maxLength"] = c["maxLength"]

        domain_hint = guess_domain(table, c["name"], engine)
        if (
            domain_hint
            and c["name"].endswith("_concept_id")
            and small_enum_domains is not None
        ):
            enum_vals = get_small_domain_enum(
                engine,
                domain_hint,
                include_nonstandard=False,
                limit=small_enum_max_size,
            )
            if enum_vals:
                # Change type to string for enum values with concept names
                if c["nullable"]:
                    prop["type"] = ["string", "null"]
                else:
                    prop["type"] = "string"
                prop["enum"] = enum_vals
                prop.setdefault("x-omop", {})["domain_id"] = domain_hint

        if field_concept_map and c["name"].lower() in field_concept_map:
            prop.setdefault("x-omop", {})["field_concept_id"] = field_concept_map[
                c["name"].lower()
            ]

        properties[c["name"]] = prop
        if not c["nullable"]:
            required.append(c["name"])

    schema_doc = {
        **TEMPLATE,
        "title": f"OMOP CDM - {table.upper()}",
        "description": f"Auto-generated JSON Schema (Draft-07) from database reflection for table {table}.",
        "properties": properties,
    }
    if required:
        schema_doc["required"] = required
    if table_level_meta:
        schema_doc["x-omop"] = table_level_meta
    return schema_doc


def write_schema_files(
    db_url: str,
    out_dir: str,
    schema: Optional[str] = None,
    tables: Optional[List[str]] = None,
    inline_small_enums: bool = True,
    small_enum_max_size: int = 1000,
    field_concept_map_files: Optional[List[str]] = None,
    required_only: bool = False,
):
    from sqlalchemy import inspect
    import csv

    os.makedirs(out_dir, exist_ok=True)
    engine = connect_engine(db_url)

    field_concept_maps = {}
    if field_concept_map_files:
        for path in field_concept_map_files:
            with open(path, "r", newline="") as f:
                rdr = csv.DictReader(f)
                for row in rdr:
                    key = row["table"].lower()
                    field_concept_maps.setdefault(key, {})
                    field_concept_maps[key][row["column"].lower()] = int(
                        row["field_concept_id"]
                    )

    insp = inspect(engine)
    available = []
    if schema:
        try:
            available = insp.get_table_names(schema=schema)
        except Exception:
            available = []
    else:
        try:
            available = insp.get_table_names()
        except Exception:
            available = []

    # Handle table selection:
    # - None: default to PERSON if exists, otherwise all tables
    # - Empty list: generate all tables
    # - Non-empty list: use specified tables
    if tables is None:
        if "person" in available:
            tables = ["person"]
        else:
            tables = available
    elif len(tables) == 0:
        # Empty list means "all tables"
        tables = available

    # If inline_small_enums is True, pass empty set to signal "try all domains"
    # The small_enum_max_size limit will control which domains are small enough
    small_domains = set() if inline_small_enums else None

    emitted = []
    for t in tables:
        fc_map = field_concept_maps.get(t.lower(), {})
        meta = {"cdm_table": t.upper()}
        schema_doc = build_table_schema(
            engine=engine,
            table=t,
            schema=schema,
            small_enum_domains=small_domains,
            small_enum_max_size=small_enum_max_size,
            table_level_meta=meta,
            field_concept_map=fc_map,
            required_only=required_only,
        )
        out_path = os.path.join(out_dir, f"{t.lower()}.schema.json")
        with open(out_path, "w") as f:
            json.dump(schema_doc, f, indent=2)
        emitted.append(out_path)
    return emitted
