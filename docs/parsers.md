# Parser Documentation

Complete reference for all document format parsers. Each parser handles a specific FASTag bank statement format or document type.

---

## Format Detection (`format_detector.py`)

The detector reads the first page text of each PDF and applies pattern matching in priority order:

| Priority | Detection Pattern | Result | Parser Used |
|----------|------------------|--------|-------------|
| 1 | "FASTag Statement" + "Sr No." | `fastag_a` | FastagFormatAParser |
| 2 | "FASTag E-Statement" | `fastag_d` | FastagFormatDParser |
| 3 | "Wallet Statement Report" / "HDFC Bank FasTag" | `fastag_d` | FastagFormatDParser |
| 4 | "Customer Details" + "Statement Date" + "Plaza Code" + "Toll Txn" | `fastag_b` | FastagFormatBParser |
| 5 | "Customer Details" + "Txn Time" + "Toll Plaza Name" | `fastag_d` | FastagFormatDParser |
| 6 | "STATEMENT OF ACCOUNT" + "Plaza Name" | `fastag_b_variant` | FastagFormatBParser |
| 7 | "Vehicle Statement" / "Fastag Statement" | `fastag_c` | FastagFormatCParser |
| 8 | "Generated on" + "Statement of Account" | `fastag_d` | FastagFormatDParser |
| 9 | "FASTAG ACCOUNT SUMMARY" | `fastag_d` | FastagFormatDParser |
| 10 | "Toll Transactions Report" / "TRANSACTIONID" + "TOLL_PLAZA_NAME" | `fastag_d` | FastagFormatDParser |
| 11 | "ICICI Bank eToll Payment" | `fastag_d` | FastagFormatDParser |
| 12 | "VEHICLE" + "SNO" + "Trip at" | `fastag_d` | FastagFormatDParser |
| 13 | "Transaction Details" + "Toll Txn" | `fastag_d` | FastagFormatDParser |
| 14 | "Plaza Code" / "Plaza Name:" | `fastag_d` | FastagFormatDParser |
| 15 | Text < 20 chars or None | `scanned_image` | VisionParser |
| 16 | Fallback | `unknown` | VisionParser (fallback) |

---

## Format A — Simple FASTag Statement (`fastag_format_a.py`)

**Issuer:** Generic FASTag providers

**PDF Structure:**
```
FASTag Statement
Name: Driver Name
Vehicle Number: AS25CC7873
Vehicle Category: VC04(Car/Jeep/VAN)
...

┌────────┬─────────────────────┬──────────────────────────┬──────────────┬──────────┐
│ Sr No. │ Date & Time         │ Remarks                  │ Credit/Debit │ Amount   │
├────────┼─────────────────────┼──────────────────────────┼──────────────┼──────────┤
│ 1      │ 26/07/2025 01:34 pm │ 19/Madanpur Toll Plaza   │ Debit        │ 65.00    │
│ 2      │ 26/07/2025 03:15 pm │ 3/Kundali Fee Plaza      │ Debit        │ 215.00   │
└────────┴─────────────────────┴──────────────────────────┴──────────────┴──────────┘
```

**Extraction Logic:**
1. Vehicle number from header: `Vehicle Number: XXXX`
2. Vehicle category from header: `Vehicle Category: VC04(Car/Jeep/VAN)`
3. Only process rows where Credit/Debit = "Debit"
4. Remarks field format: `{lane_number}/{Plaza Name}` → extract text after `/`
5. Date parsed with flexible parser (handles 12h AM/PM and 24h formats)

**Fields Extracted:** toll_plaza_name, vehicle_number, vehicle_category, amount, date

---

## Format B — Kotak Corporate + SOA (`fastag_format_b.py`)

### Sub-variant 1: Kotak 15-Column

**Issuer:** Kotak Mahindra Bank (corporate FASTag)

**PDF Structure:**
```
Customer Details
  Statement Date: ...
Vehicle Summary
  [Barcode] | Tag ID | Vehicle Number | Trip Count | Total Debit
Transaction Details

┌──────────────┬──────────┬──────┬───────────┬───────────────────┬───────┬────────┬─────┬──────┬──────────┬──────────────┬──────┬────────────┬───────┬──────────┐
│ Date & Time  │ Type     │ TxnID│ Plaza Code│ Description       │ Debit │ Credit │ Open│Close │ ProcDate │ TxnDate      │ Trip │ VRN        │ TagID │ Group    │
├──────────────┼──────────┼──────┼───────────┼───────────────────┼───────┼────────┼─────┼──────┼──────────┼──────────────┼──────┼────────────┼───────┼──────────┤
│ 08/01/2025   │ Toll Txn │ ...  │ 002003    │ Plaza\nName:\n    │ 215   │        │ ... │ ...  │ ...      │ 08/01/2025   │ 1234 │ DL01MA6238 │ ...   │ Fleet A  │
│ 10:30:00 AM  │          │      │           │ Kundali           │       │        │     │      │          │ 10:30:00 AM  │      │            │       │          │
└──────────────┴──────────┴──────┴───────────┴───────────────────┴───────┴────────┴─────┴──────┴──────────┴──────────────┴──────┴────────────┴───────┴──────────┘
```

**Extraction Logic:**
1. Filter: only rows where `Type` = "Toll Txn"
2. Plaza code from column [3] (6-digit NPCI code)
3. Plaza name from column [4]: strip "Plaza\nName:\n" prefix
4. Vehicle from column [12] (VRN) — handles `\n` inside cell
5. Date from column [10] (Transaction Date) — US format `MM/DD/YYYY HH:MM:SS AM/PM`
6. Amount from column [5] (Debit)
7. Fallback vehicle from "Vehicle Summary" table on page 1

**Important:** Kotak uses US date format (MM/DD/YYYY), not Indian (DD/MM/YYYY).

### Sub-variant 2: STATEMENT OF ACCOUNT (9-Column)

**PDF Structure:**
```
STATEMENT OF ACCOUNT
VRN/Chassis No: DL01AB1234

┌──────────────┬───────────────┬──────┬────────────────┬─────────┬────────────────┬────────┬───────┬──────────────┐
│ Reader Date  │ Processed Date│ TxnID│ Plaza Name     │ Plaza ID│ Activity       │ Credit │ Debit │ Closing Bal  │
├──────────────┼───────────────┼──────┼────────────────┼─────────┼────────────────┼────────┼───────┼──────────────┤
│ 15/07/2025   │ 15/07/2025    │ ...  │ Kundali        │ 002003  │ Toll Debit     │        │ 215   │ 1234.56      │
│ 10:30:00     │ 10:35:00      │      │                │         │                │        │       │              │
└──────────────┴───────────────┴──────┴────────────────┴─────────┴────────────────┴────────┴───────┴──────────────┘
```

**Extraction Logic:**
1. Dynamic column detection from header row (column names vary between issuers)
2. Filter: only rows where Activity = "Toll Debit"
3. Skip: "Pool to Tag Autopay" rows (duplicate wallet entries)
4. Vehicle from header: "VRN/Chassis No" field

---

## Format C — LogiPe / Third-Party Issuer (`fastag_format_c.py`)

**Issuer:** LogiPe, third-party FASTag aggregators

**PDF Structure:**
```
Vehicle Statement
Business Name: ... Vehicle No:-KA04AC7161
Fastag Statement
OpeningBalance: ... ClosingBalance: ... AccountSpends: ... AccountLoads: ...

┌─────────────────────┬─────────────────────┬────────────┬────────────────────────┬─────────────────────┬───────┐
│ Date&Time           │ TransactionDate&Time│ vehicleNo  │ TransactionDetails     │ TransactionID       │ Debit │
├─────────────────────┼─────────────────────┼────────────┼────────────────────────┼─────────────────────┼───────┤
│ 2025-08-0102:41:08  │ 2025-08-0102:41:08  │ KA04AC7161 │ HoskoteToll Plaza      │ 2508011437085_360042│ 70    │
└─────────────────────┴─────────────────────┴────────────┴────────────────────────┴─────────────────────┴───────┘
```

**Extraction Logic:**
1. Vehicle number from header: `Vehicle No:-XXXX`
2. **Critical:** Amount is in column [5] (Debit), NOT column [4] (TransactionID looks like a number!)
3. Date format quirk: `2025-08-0102:41:08` (no space between date and time) — parser inserts space at position 10
4. **Multi-page handling:** Page 2+ have continuation tables without headers — reuses column mapping from page 1
5. Plaza name from column [3] (TransactionDetails)

---

## Format D — Multi-Variant Catchall (`fastag_format_d.py`)

The largest parser (1,300+ lines). Auto-detects sub-variant from text keywords and routes internally.

### D1: FASTag E-Statement (ICICI/Airtel/etc.)

**Table:** 6+ columns with Date & Time, Activity, Transaction Description, Amount(DR)

**Key logic:**
- Filters out Payment/Recharge/UPI rows via Activity column
- Skips non-toll tables (those containing "convenience", "gst" in headers)
- Handles vehicle identifier rows (e.g., "CG04PM8953 - 37238150") as vehicle context
- Fallback: when DR column is NULL in table but amounts are visible in raw text, extracts amounts from text via regex

### D2: HDFC Wallet Statement Report

**Table:** 14 columns. Filter: Narration="TOLLTXN" AND Transaction Type="DEBIT"

**Key logic:**
- Word-join handles newline-split names in Toll Name column ("pla\nza" → "plaza")
- If previous line ends lowercase and next starts lowercase, merges without space

### D3: Generated on / Statement of Account (Wheeleye)

**Table:** 7 columns. Transaction Type contains "Issuer Debit Transaction for toll fare - {CODE} - {PLAZA}"

**Key logic:**
- Plaza code ALWAYS extracted from Transaction Type column text (not a separate column)
- Plaza name from column [6] (dedicated column), with fallback to Transaction Type text
- Validates vehicle numbers (rejects Tag IDs like "EB30163" that don't match registration pattern)

### D4: Trip Format

**Table:** 6 columns (VEHICLE, SNO, DATE, TYPE, IN, OUT)

**Key logic:**
- Plaza name from TYPE column: "Trip at {name}"
- Amount from OUT column [5]
- Skip "Top-Up" rows
- Date format: DD-Mon-YYYY (e.g., "01-Jul-2025")

### D5: Plain Transactions

**Table:** 6 columns (DateTime, LicencePlate, PlazaCode, Description, TxnID, Amount(DR))

**Key logic:**
- Description format: "Plaza Name:{name}- Lane ID:{lane}" → regex extraction
- Filters "Total" rows (aggregate summary lines)

### D6: Kotak No-Header

Same 15-column structure as Format B but starts directly with "Transaction Details" (no "Customer Details" header section). Falls through to text-based extraction if tables fail.

### D7: SBI Toll Transactions Report

**Table:** 10-11 columns (TRANSACTIONID, AMOUNT IN RS, TRANSACTION_DATE, TRANSACTION_TIME, VEHICLENO, TOLL_PLAZA_ID, TOLL_PLAZA_NAME, ...)

**Key logic:**
- Filter: TRANSACTIONTYPE="Debit" AND TRANSACTIONSTATUS="Success"
- All column names are UPPERCASE without spaces

### D8: ICICI Bank eToll Payment

**Table:** 6 columns (Trip No, Trip Date, Location (Plaza-Lane), Licence Plate, Tag Serial, Toll Amount)

**Key logic:**
- Plaza names are concatenated without spaces: "RajchandrapurTollPlaza"
- Skip "Total" summary rows

### D9: BlackBuck / IDFC First Bank (FASTAG ACCOUNT SUMMARY)

**Description-based parsing** (amounts in table, plaza info in text descriptions):

**Description patterns:**
- "Toll Payment at {Plaza} - {State}" (BlackBuck)
- "Issuer Debit Transaction for toll fare - {CODE} - {PLAZA}" (IDFC)
- "Trip is posted to Tag Account...at Plaza {Name}." (old format)

**Key logic:**
- Date format: "1 Mar 26 07:11 PM" or "30 Sep 25 12:48 PM" (custom parser)
- Text-based regex fallback when table extraction fails
- Filter: only "Debit" nature rows; skip "Credit", "Recharge", "Corporate"

### D10: Generic Fallback

Last resort for unrecognized digital PDFs — looks for any line containing both a date and a monetary amount. Sets confidence to "medium" and flags for review.

---

## Vision Parser (`vision_parser.py`)

Handles all documents that can't be digitally parsed: scanned PDFs, JPEG photos, unrecognized formats.

**Model:** Google Gemini 3.1 Flash Lite (`gemini-3.1-flash-lite`)

**Process:**
1. Check cache (by file MD5 hash) — return immediately if cached
2. Read file bytes, determine MIME type (JPEG/PNG/PDF)
3. Send to Gemini with structured extraction prompt
4. Parse JSON response (handles markdown code block wrapping)
5. Cache response for future runs
6. Convert to `TollTransaction` objects

**Prompt Design (gemini_prompt.txt):**

The prompt instructs Gemini to:
- Identify document type from a predefined list (or describe freely)
- Extract into 3 possible arrays: `toll_plaza_metadata[]`, `checkpost_metadata[]`, `other_formats[]`
- Follow strict field-value rules: `null` if not present, `"blurred"` if unreadable, actual value if clear
- Extract EVERY row from transaction tables (no summarizing)
- Never guess vehicle numbers from serial/receipt/token numbers
- Skip credit/recharge/top-up rows — only debit/toll transactions
- For multi-page documents: each page = one entry

**Response Handling:**

The `convert_to_transaction()` method handles:
- `toll_plaza_metadata[]` → normal toll transactions
- `checkpost_metadata[]` → MCD/SDMC/checkpost records (maps pass_amount or tax_amount to amount)
- `other_formats[]` → non-toll documents (logged but filtered from main output)
- Backward compatibility with older response formats (transactions[], toll_information[])
- Monthly pass metadata (maps pass fields to transaction fields)

---

## Validation Rules (Applied Across All Parsers)

| Rule | Logic | Action on Failure |
|------|-------|-------------------|
| Amount must be positive | `amount > 0` | Skip row entirely |
| Date must be parseable | Tries 15+ formats | Flag `date_parse_failed` |
| Vehicle must match Indian registration | `^[A-Z]{2}\d{2}[A-Z]` pattern | Reject Tag IDs, use fallback |
| Plaza name must not be empty | `len(name.strip()) > 0` | Flag `plaza_name_empty` |
| Summary/total rows excluded | Cell text contains "Total" | Skip row |
| Credits/reloads excluded | Activity ≠ "Debit"/"Toll Txn"/"Toll Debit" | Skip row |
| Duplicate wallet entries excluded | Activity = "Pool to Tag Autopay" | Skip row |
| Non-toll tables excluded | Header contains "convenience", "gst" | Skip entire table |
| Amount sanity check | ₹5 < amount < ₹5000 | Flag `amount_unusual` |

---

## Adding a New Format

1. **Identify the format** — get a sample PDF, note the keyword(s) that uniquely identify it
2. **Add detection rule** — in `format_detector.py`, add an `if` clause with your keywords
3. **Create parser** — either a new file in `parsers/` or a new method in `fastag_format_d.py`
4. **Register** — in `parsers/base.py → init_parsers()`, register the new parser
5. **Test** — run on sample files, verify extraction against manually-read values
