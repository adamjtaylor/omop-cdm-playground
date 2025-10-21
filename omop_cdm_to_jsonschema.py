import argparse
import os
import sys
import glob
import textwrap


def log(msg):
    print(msg, flush=True)


def exec_duckdb_sql(con, sql):
    try:
        con.execute(sql)
    except Exception as e:
        raise RuntimeError(f"Error running SQL:\n{sql}\n{e}")


def load_cdm_sql(con, ddl_dir):
    # Execute duckdb SQL files if provided (order: ddl, pk, fk, indices)
    ordered = [
        "*_ddl.sql",
        "*_primary_keys.sql",
        "*_foreign_keys.sql",
        "*_indices.sql",
    ]
    for pat in ordered:
        for path in sorted(glob.glob(os.path.join(ddl_dir, pat))):
            log(f"Executing {os.path.basename(path)}")
            sql = open(path, "r").read()
            # Remove schema placeholder and HINT comments for DuckDB compatibility
            sql = sql.replace("@cdmDatabaseSchema.", "")
            sql = "\n".join(
                line
                for line in sql.split("\n")
                if not line.strip().startswith("--HINT")
            )
            # Replace CREATE TABLE with CREATE OR REPLACE TABLE to handle existing views
            sql = sql.replace("CREATE TABLE", "CREATE OR REPLACE TABLE")
            exec_duckdb_sql(con, sql)


def create_vocab_views(con, athena_dir):
    # Create zero-copy views over TSVs: concept (required), vocabulary (optional)
    # The Athena files are tab-delimited TSVs with header row.
    def mkview(name, filename):
        path = os.path.join(athena_dir, filename)
        if not os.path.exists(path):
            log(f"WARNING: {filename} not found in {athena_dir}; skipping view {name}")
            return
        sql = f"""
        CREATE OR REPLACE VIEW {name} AS
        SELECT *
        FROM read_csv(
            '{path}',
            delim='\\t',
            header=TRUE,
            quote='"',
            escape='"',
            nullstr='',
            ignore_errors=TRUE
        );
        """
        exec_duckdb_sql(con, sql)
        log(f"Created/updated view '{name}' -> {path}")

    # Use different names for vocab views to avoid conflicts with tables
    mkview("athena_concept", "CONCEPT.csv")
    mkview("athena_vocabulary", "VOCABULARY.csv")
    # Optional helpful views (not required for enums)
    optional = [
        "DOMAIN.csv",
        "RELATIONSHIP.csv",
        "CONCEPT_RELATIONSHIP.csv",
        "CONCEPT_ANCESTOR.csv",
        "CONCEPT_SYNONYM.csv",
        "DRUG_STRENGTH.csv",
    ]
    for fn in optional:
        if os.path.exists(os.path.join(athena_dir, fn)):
            name = "athena_" + os.path.splitext(fn)[0].lower()
            mkview(name, fn)


def assert_vocab_ready(con):
    # Sanity checks: athena_concept exists and returns at least some rows
    try:
        n = con.execute("SELECT COUNT(*) FROM athena_concept").fetchone()[0]
    except Exception as e:
        raise RuntimeError(
            "The 'athena_concept' view/table is missing. "
            "Ensure Athena TSVs are available and views were created."
        ) from e
    if n == 0:
        log("WARNING: athena_concept is present but has 0 rows. Enums will be empty.")


def print_vocab_version(con):
    try:
        row = con.execute(
            """
            SELECT vocabulary_version
            FROM athena_vocabulary
            WHERE vocabulary_id = 'OMOP Extension'
            LIMIT 1
            """
        ).fetchone()
        if row and row[0]:
            log(f"Detected Vocabulary version (OMOP Extension): {row[0]}")
    except Exception:
        pass


def build_json_schemas(
    db_url,
    out_dir,
    tables,
    inline_small_enums,
    small_enum_max_size,
    field_concept_csvs,
    required_only,
):
    # Import generator
    from omop_schema_builder import write_schema_files

    emitted = write_schema_files(
        db_url=db_url,
        out_dir=out_dir,
        schema=None,  # DuckDB default
        tables=tables,  # Pass tables as-is (None, [], or list of table names)
        inline_small_enums=inline_small_enums,
        small_enum_max_size=small_enum_max_size,
        field_concept_map_files=field_concept_csvs if field_concept_csvs else None,
        required_only=required_only,
    )
    return emitted


def main():
    p = argparse.ArgumentParser(
        description="Create OMOP CDM in DuckDB, expose Athena vocab via views, and emit Draft-07 JSON Schemas."
    )
    p.add_argument(
        "--duckdb-path",
        required=True,
        help="Path to DuckDB database file (created if missing).",
    )
    p.add_argument(
        "--ddl-dir",
        help="Directory containing OMOP DDL SQL files for DuckDB (optional).",
    )
    p.add_argument(
        "--athena-dir",
        required=True,
        help="Directory with Athena TSVs (CONCEPT.csv, VOCABULARY.csv, ...).",
    )
    p.add_argument(
        "--out-dir", required=True, help="Output directory for JSON Schemas."
    )
    p.add_argument(
        "--tables",
        nargs="*",
        help="Specific tables to emit (default: PERSON if exists, or all if --all-tables is set).",
    )
    p.add_argument(
        "--all-tables",
        action="store_true",
        help="Generate schemas for all tables in the database.",
    )
    p.add_argument(
        "--no-inline-enums",
        action="store_true",
        help="Disable inlining small-domain enums.",
    )
    p.add_argument(
        "--small-enum-max-size",
        type=int,
        default=100000,
        help="Max enum size to inline.",
    )
    p.add_argument(
        "--required-only",
        action="store_true",
        help="Only include required (non-nullable) fields in the schema.",
    )
    p.add_argument(
        "--field-concept-csv",
        action="append",
        help="CSV mapping table,column,field_concept_id (repeatable).",
    )

    args = p.parse_args()

    # Connect to DuckDB and set up
    try:
        import duckdb
    except ImportError:
        print("Please install duckdb: pip install duckdb", file=sys.stderr)
        sys.exit(1)

    con = duckdb.connect(args.duckdb_path)
    log(f"Opened DuckDB at {args.duckdb_path}")

    if args.ddl_dir:
        load_cdm_sql(con, args.ddl_dir)

    # Create zero-copy views for vocab
    create_vocab_views(con, args.athena_dir)
    assert_vocab_ready(con)
    print_vocab_version(con)

    # Prepare SQLAlchemy URL for generator
    db_url = f"duckdb:////{os.path.abspath(args.duckdb_path)}"

    # Ensure dependencies for generator
    missing = []
    try:
        import sqlalchemy  # noqa
    except Exception:
        missing.append("sqlalchemy")
    try:
        import duckdb_engine  # noqa
    except Exception:
        missing.append("duckdb-engine")
    if missing:
        pip_cmd = "pip install " + " ".join(missing)
        print(
            textwrap.dedent(
                f"""
        Missing dependencies: {', '.join(missing)}
        Install them with:
            {pip_cmd}
        """
            ).strip()
        )
        sys.exit(2)

    # Emit schemas
    # If --all-tables is set, pass empty list to signal "all tables"
    # If --tables is specified, use those
    # Otherwise pass None to use default behavior (PERSON if exists)
    if args.all_tables:
        tables_to_generate = []  # Empty list signals "generate all"
    elif args.tables:
        tables_to_generate = args.tables
    else:
        tables_to_generate = None  # None signals "default behavior"

    emitted = build_json_schemas(
        db_url=db_url,
        out_dir=args.out_dir,
        tables=tables_to_generate,
        inline_small_enums=not args.no_inline_enums,
        small_enum_max_size=args.small_enum_max_size,
        field_concept_csvs=args.field_concept_csv,
        required_only=args.required_only,
    )

    log("Generated schema files:")
    for pth in emitted:
        log(f" - {pth}")


if __name__ == "__main__":
    main()
