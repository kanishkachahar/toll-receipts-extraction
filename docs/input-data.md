# Input Data Documentation

This document describes all input data consumed by the pipeline. These files are gitignored for privacy but documented here in full detail so anyone can understand the pipeline's expectations.

---

## Directory Layout

```
internal input data/
├── .env                                          ← API keys (2 keys)
├── documents for extracttion/                    ← 33,000+ toll documents
│   ├── new data/                                 ← Latest batch (103 files)
│   ├── toll_charges__fastag_e_statements/        ← FASTag PDFs (digital)
│   ├── toll_charges__physical_slips/             ← Physical receipts (mixed)
│   └── toll_proof_images/                        ← Proof images by type
│       ├── physical_slips/
│       ├── monthly_passes/
│       └── fastag_e_statements/
└── internal vehicle no to vehicle type mapping/  ← Vehicle reference data
    ├── vehicle_repo_report*.csv                  ← 853,869 vehicle registrations
    └── vehicle mapping.md                        ← Type → Category rules
```

> **Note:** The folder name "extracttion" (double 't') is a typo in the original data — kept as-is to avoid breaking path references in config.json.

---

## Environment Variables (`.env`)

```env
GOOGLE_API_KEY=<gemini-vision-ai-key>
GOOGLE_MAPS_API_KEY=<google-places-geocoding-key>
```

| Key | Used By | Purpose |
|-----|---------|---------|
| `GOOGLE_API_KEY` | `vision_parser.py`, `vision_batch_processor.py` | Gemini 3.1 Flash Lite API for OCR/extraction from scanned documents |
| `GOOGLE_MAPS_API_KEY` | `geocode_toll_plazas.py` | Google Places Text Search + Place Details for geocoding toll plaza locations |

The `.env` file is loaded by `main.py` at startup via manual parsing (no python-dotenv dependency needed).

---

## File Naming Convention

**ALL** reimbursement documents follow this strict naming pattern:

```
TRP_FMS_REIMBURSEMENT_{Period}_{CostCenter}_{ContractCode}_{VehicleNumber}_{Category}_MONTH_{SubType}-REIM{RequestID}-{UniqueID}.{ext}
```

**Breakdown:**

| Segment | Example | Meaning |
|---------|---------|---------|
| `TRP_FMS_REIMBURSEMENT` | — | Fixed prefix (Transport Fleet Management System) |
| `{Period}` | `2025-07` | Reimbursement month (YYYY-MM) |
| `{CostCenter}` | `1015` | Internal cost center code (business unit) |
| `{ContractCode}` | `1412CACE22000HP` | Vehicle contract identifier (internal tracking) |
| `{VehicleNumber}` | `DL01LY6484` | Vehicle registration number (authoritative) |
| `{Category}` | `Toll Charges` | Expense category (always "Toll Charges" in this context) |
| `MONTH` | — | Fixed literal (monthly reimbursement cycle) |
| `{SubType}` | `Monthly Passes` | Document sub-classification |
| `REIM{RequestID}` | `REIM10152025071754909293` | Reimbursement request ID (unique) |
| `{UniqueID}` | `1754909293` | Unique document identifier |
| `.{ext}` | `.pdf` / `.jpeg` | File extension |

**SubType values:**
- `FastTag E-Statements` — bank-generated FASTag statement PDFs
- `Physical Slips` — photos/scans of paper toll booth receipts
- `Monthly Passes` — highway monthly/annual pass documents

**Critical design decision:** The `{VehicleNumber}` in the filename is extracted by `extract_vehicle_from_filename()` and used as the authoritative vehicle when the PDF content doesn't contain one. The filename vehicle is always correct (assigned by the fleet management system).

**Example filenames:**
```
TRP_FMS_REIMBURSEMENT_2025-07_1015_1412CACE22000HP_DL01LY6484_Toll Charges_MONTH_Monthly Passes-REIM10152025071754909293-1754909293.pdf
TRP_FMS_REIMBURSEMENT_2025-07_1023_NATCCACE230004R_MP09LR3849_Toll Charges_MONTH_Physical Slips-REIM10232025071754115162-1754115162.jpeg
```

---

## Document Types by Folder

### `toll_charges__fastag_e_statements/` (~19,000 files)

Bank-issued FASTag transaction statement PDFs. These are digitally generated (machine-readable text, no OCR needed). Highest reliability — exact transaction data from banking systems.

**Processing:** pdfplumber table extraction → Format A/B/C/D parsers

**Content:** Each PDF contains a single FASTag wallet's transaction history for a period. Can contain 1-200+ transactions per PDF depending on trip volume.

### `toll_charges__physical_slips/` (~2,000 files)

Driver-submitted physical toll receipt photos/scans. Mixed content:
- Some are actually FASTag statements misfiled as physical (processed with digital parsers)
- Some are scanned images of paper receipts (no extractable text → Vision AI)
- Some are JPEG photos taken at toll booths (Vision AI)

### `toll_proof_images/physical_slips/` (~5,000 files)

Organized proof images specifically of physical toll booth receipts. Predominantly scanned PDFs and JPEG photos requiring Vision AI.

### `toll_proof_images/monthly_passes/` (~4,000 files)

Monthly/annual highway passes, MCD (Municipal Corporation of Delhi) windshield passes, SDMC (South Delhi Municipal Corporation) passes. All require Vision AI for extraction.

### `toll_proof_images/fastag_e_statements/` (~3,000 files)

Additional FASTag statement proofs — processed with digital parsers.

### `new data/` (103 files)

Latest batch of incoming documents. Contains 84 PDFs + 19 JPEGs. Same mix of formats as above. Added incrementally as new reimbursement claims are submitted.

---

## Vehicle Mapping Reference

### `vehicle_repo_report*.csv` (853,869 rows)

The fleet's complete vehicle registry. Two CSV files matching the glob pattern:
```
vehicle_repo_report_all_transporters_2026-06-26 01_09_53.583996+00_00 - ....csv
vehicle_repo_report2026-05-25 05_49_32.534102+00_00.csv
```

**Schema:**

| Column | Type | Example | Description |
|--------|------|---------|-------------|
| Registration number | string | "DL01LY6484" | Vehicle registration (may have spaces/hyphens) |
| Vehicle Type | string | "Truck 17Ft" | Internal fleet vehicle classification |

The pipeline normalizes registration numbers (strips spaces, uppercases, inserts leading zero) before lookup.

**Coverage:** 853,869 unique vehicles. After processing, only 137 out of 638,275 transactions had unmatched vehicles (99.98% hit rate).

### `vehicle mapping.md`

Markdown rules mapping ~50+ raw vehicle types to 6 normalized toll pricing categories:

| Normalized Category | Toll Pricing Slab | Example Vehicle Types |
|--------------------|-------------------|----------------------|
| 2 Wheeler | Lowest | Motorcycle, Electric Bike |
| 3 Wheeler Commercial | Low | Auto rickshaw, Piaggio, Electric 3W |
| LCV (Light Commercial Vehicle) | Medium | Tata Ace, Truck 9-17Ft, Pickup, Van |
| Bus/Truck | High | Truck 19-32Ft, Standard bus |
| Upto 3 Axle Vehicle | Higher | Truck 32Ft MXL, 3-axle heavy |
| 4 to 6 Axle | Highest | Trailer 43-46Ft, Multi-axle, B-Double |

These categories align with NHAI (National Highway Authority of India) toll pricing slabs, enabling the business to validate whether the charged toll amount matches the expected rate for the vehicle category.

---

## Reference Data (`toll-price-extraction/data/`)

### `toll_master.csv` (~1,500 rows, ~11 MB)

National toll master database — a cleaned, deduplicated record of all known Indian toll plazas. Used by `match_toll_master.py` to validate extracted plaza names.

**Schema:**

| Column | Type | Description |
|--------|------|-------------|
| dlv_id | string | Unique identifier (format: "code:002003" or "xy:28.5,77.3") |
| final_name | string | Canonical display name |
| toll_name_backend | string | Backend system name |
| alias_toll_name | string | Pipe-separated aliases ("Kundali\|Kundli\|Kundali Fee") |
| toll_alias_name_backend | string | Backend aliases |
| plaza_code | string | 6-digit NPCI geocode (zero-padded) |
| city | string | City/town |
| state | string | State name |
| toll_lat | float | Latitude |
| toll_lng | float | Longitude |
| pricing_type | string | "flat" / "close_loop" / "expressway" |
| final_pricing | JSON string | Pricing data by vehicle category |

---

## Volume Summary

| Source | Approx Files | File Types | Processing |
|--------|-------------|------------|-----------|
| FASTag e-statements | ~19,000 | PDF (digital) | pdfplumber |
| Physical slips | ~2,000 | PDF + JPEG | Mixed |
| Proof images (physical) | ~5,000 | PDF + JPEG | Vision AI |
| Proof images (monthly passes) | ~4,000 | PDF + JPEG | Vision AI |
| Proof images (FASTag) | ~3,000 | PDF (digital) | pdfplumber |
| New data | 103 | PDF + JPEG | Both |
| **TOTAL** | **~33,343** | | |

Of these: **19,937** are digitally parsed, **13,406** require Vision AI.

---

## Adding New Input Data

1. Place files in any existing directory, OR
2. Create a new directory and add it to `config.json → input_dirs`:

```json
{
  "input_dirs": {
    "my_new_source": "../path/to/new/folder"
  }
}
```

No code changes needed — the pipeline auto-discovers `.pdf`, `.jpeg`, `.jpg`, `.png` files in configured directories.
