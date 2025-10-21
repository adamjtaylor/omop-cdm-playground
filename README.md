# OMOP CDM to JSON Schema

Convert OMOP Common Data Model (CDM) database tables into JSON Schema documents with automatic enum generation for concept fields.

## Features

- **Automatic Schema Generation**: Reflects database structure and generates JSON Schema Draft-07 documents
- **Smart Enum Generation**: Automatically adds enum values for concept_id fields from small domains (Gender, Race, Ethnicity, Type Concept, Visit, Unit, etc.)
- **Dynamic Domain Detection**: Uses fuzzy matching against OMOP vocabulary to automatically map concept fields to their domains
- **Concept Name Format**: Enum values include both concept name and ID in human-readable format: `"MALE [8507]"`
- **Configurable Limits**: Control which domains get enums based on concept count thresholds
- **Athena Vocabulary Support**: Loads vocabulary CSV files from Athena downloads

## Installation

```bash
# Create virtual environment
python -m venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt
```

## Usage

### Basic Usage

Generate schemas for all tables:

```bash
python omop_cdm_to_jsonschema.py \
  --duckdb-path omop.duckdb \
  --athena-dir athena_export_20251021 \
  --all-tables \
  --out-dir output
```

### Generate Specific Tables

```bash
python omop_cdm_to_jsonschema.py \
  --duckdb-path omop.duckdb \
  --athena-dir athena_export_20251021 \
  --tables person death visit_occurrence \
  --out-dir output
```

### Control Enum Size

Control the maximum number of concepts for enum generation:

```bash
python omop_cdm_to_jsonschema.py \
  --duckdb-path omop.duckdb \
  --athena-dir athena_export_20251021 \
  --all-tables \
  --out-dir output \
  --small-enum-max-size 50000
```

### Disable Enums

```bash
python omop_cdm_to_jsonschema.py \
  --duckdb-path omop.duckdb \
  --athena-dir athena_export_20251021 \
  --tables person \
  --out-dir output \
  --no-inline-enums
```

## Command Line Options

| Option | Description | Default |
|--------|-------------|---------|
| `--duckdb-path` | Path to DuckDB database file | Required |
| `--athena-dir` | Directory containing Athena vocabulary CSV files | Required |
| `--out-dir` | Output directory for JSON Schema files | Required |
| `--tables` | Specific table names to generate (space-separated) | PERSON if exists |
| `--all-tables` | Generate schemas for all tables in database | False |
| `--small-enum-max-size` | Maximum concepts for enum generation | 1000 |
| `--no-inline-enums` | Disable enum generation for small domains | False |
| `--required-only` | Only output required fields |

## Output Format

Each table generates a JSON Schema file with:

- **JSON Schema Draft-07** compliance
- **Type definitions** from database column types
- **Nullable fields** as union types: `["string", "null"]`
- **Date/datetime formats** for temporal fields
- **Enum values** for concept_id fields from small domains
- **OMOP metadata** in `x-omop` extension properties

### Example Output

```json
{
  "$schema": "http://json-schema.org/draft-07/schema#",
  "type": "object",
  "title": "OMOP CDM - PERSON",
  "properties": {
    "person_id": {
      "type": "integer"
    },
    "gender_concept_id": {
      "type": "string",
      "enum": [
        "MALE [8507]",
        "FEMALE [8532]",
        "AMBIGUOUS [44814664]",
        "UNKNOWN [44814650]"
      ],
      "x-omop": {
        "domain_id": "Gender"
      }
    },
    "birth_datetime": {
      "type": ["string", "null"],
      "format": "date-time"
    }
  },
  "x-omop": {
    "cdm_table": "PERSON"
  }
}
```

## Domain Detection

The tool automatically detects concept domains using:

1. **Dynamic vocabulary queries**: Fuzzy matches column names against available domains in the OMOP vocabulary
2. **Pattern matching**: Handles variations like `anatomic_site_concept_id` → `Spec Anatomic Site`
3. **Special cases**: `*_type_concept_id` always maps to "Type Concept" domain
4. **Fallback mappings**: Common domains like Gender, Race, Ethnicity, etc.

### Domains with Automatic Enums

Small domains that typically get enum values (when below size threshold):

- **Gender** (~4 concepts): MALE, FEMALE, AMBIGUOUS, UNKNOWN
- **Race** (~1,406 concepts): Various race categories
- **Ethnicity** (~148 concepts): Hispanic, Not Hispanic, Unknown
- **Type Concept** (~80 concepts): EHR, Claim, Registry, etc. (record provenance)
- **Visit** (~263 concepts): Inpatient, Outpatient, Emergency Room, etc.
- **Unit** (~1,039 concepts): mg, mL, kg, etc.
- **Specimen** (~1,491 concepts): Blood, Tissue, Urine, etc.
- **Spec Anatomic Site** (~25,449 concepts): Anatomic locations for specimens
- **Meas Value Operator** (~2 concepts): =, <, >, etc.

## Understanding Type Concept Fields

Fields ending in `_type_concept_id` represent the **provenance or source** of the record, not the clinical "type". For example:

- `death_type_concept_id`: Where the death information came from (Death Certificate, EHR, Registry, etc.)
- `visit_type_concept_id`: Where the visit information came from (EHR, Claim, etc.)
- `specimen_type_concept_id`: Where the specimen record came from (Lab system, EHR, etc.)

## Requirements

- Python 3.12+
- DuckDB database with OMOP CDM v5.4 structure
- Athena vocabulary CSV export files
- Dependencies: `duckdb`, `sqlalchemy`, `duckdb-engine`

## Athena Vocabulary Files

Download vocabulary files from [Athena](https://athena.ohdsi.org/):

1. Select vocabularies (at minimum: SNOMED, RxNorm, LOINC, and OMOP Extension)
2. Download the ZIP file
3. Extract to a directory
4. Point `--athena-dir` to this directory

Required files:
- `CONCEPT.csv`
- `VOCABULARY.csv`
- `DOMAIN.csv`
- `CONCEPT_RELATIONSHIP.csv`
- `CONCEPT_ANCESTOR.csv`

## Database Setup

The tool expects:
1. A DuckDB database with OMOP CDM v5.4 table structure (DDL applied)
2. Tables created using the OMOP CDM DDL for DuckDB
3. The tool will create views from Athena CSV files (prefixed with `athena_*` to avoid conflicts)

## License

MIT

## Contributing

Contributions welcome! Please ensure:
- Code follows existing patterns
- Documentation is updated
- Test with various OMOP CDM tables
