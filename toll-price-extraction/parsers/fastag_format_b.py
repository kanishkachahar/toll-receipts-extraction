"""
Parser for FASTag Format B — Kotak bank corporate FASTag statement.

Structure:
    Customer Details (header)
    Vehicle Summary (barcode, tag id, vehicle number, trip count, debit total)
    Transaction Details (15-column table with Toll Txn rows)

Table columns (15):
    [0]  Date and Time (processing)
    [1]  Type ("Toll Txn")
    [2]  Unique Transaction ID
    [3]  Plaza Code (6-digit)
    [4]  Transaction Description ("Plaza\\nName:\\n{name}")
    [5]  Debit Amt
    [6]  Credit Amt
    [7]  Opening Balance
    [8]  Closing Balance
    [9]  Processing Date
    [10] Transaction Date
    [11] Trip Number
    [12] VRN (vehicle registration, may have \\n)
    [13] TAG ID
    [14] Group Name

Also handles "STATEMENT OF ACCOUNT" variant (fastag_b_variant) which has:
    Plaza Name | Plaza ID | Activity | Credit | Debit columns
"""

import re
import os
import pdfplumber
from datetime import datetime
from typing import Optional

from parsers.base import BaseParser
from models.transaction import TollTransaction
from utils.normalizers import normalize_vehicle_number, parse_amount, parse_date_flexible


class FastagFormatBParser(BaseParser):
    """Parser for Kotak bank corporate FASTag format and STATEMENT OF ACCOUNT variant."""

    @property
    def format_name(self) -> str:
        return "FASTag Format B (Kotak Corporate / Statement of Account)"

    def parse(self, file_path: str) -> list[TollTransaction]:
        """Extract transactions from a Format B FASTag PDF."""
        transactions = []

        try:
            with pdfplumber.open(file_path) as pdf:
                first_text = pdf.pages[0].extract_text() or ""

                # Detect sub-variant
                if "STATEMENT OF ACCOUNT" in first_text:
                    transactions = self._parse_statement_of_account(pdf, file_path)
                else:
                    transactions = self._parse_kotak_format(pdf, file_path)

        except Exception as e:
            print(f"  ⚠️  Error parsing Format B file {os.path.basename(file_path)}: {e}")

        return transactions

    def _parse_kotak_format(self, pdf, file_path: str) -> list[TollTransaction]:
        """Parse the standard Kotak 15-column format."""
        transactions = []

        # Extract vehicle number from Vehicle Summary table on page 1
        header_vehicle = self._extract_header_vehicle_kotak(pdf.pages[0])

        for page in pdf.pages:
            tables = page.extract_tables()
            if not tables:
                continue

            for table in tables:
                if not table or len(table) < 2:
                    continue

                # Find the Transaction Details table (has "Toll Txn" rows)
                for row in table:
                    if not row or len(row) < 6:
                        continue

                    # Check if this is a Toll Txn row
                    row_type = str(row[1] or "").strip().replace("\n", " ")
                    if "Toll Txn" not in row_type:
                        continue

                    txn = self._parse_kotak_row(row, header_vehicle, file_path)
                    if txn:
                        transactions.append(txn)

        return transactions

    def _parse_kotak_row(
        self, row: list, header_vehicle: str, file_path: str
    ) -> Optional[TollTransaction]:
        """Parse a single Kotak transaction row (15 columns)."""
        try:
            # Cell [3]: Plaza Code
            plaza_code = str(row[3] or "").strip().replace("\n", "")

            # Cell [4]: Plaza Name (format: "Plaza\nName:\n{name}")
            plaza_desc = str(row[4] or "").strip()
            plaza_name = self._clean_plaza_name_kotak(plaza_desc)

            # Cell [5]: Debit Amount
            debit_str = str(row[5] or "").strip().replace("\n", "")
            amount = parse_amount(debit_str)
            if amount is None or amount <= 0:
                return None

            # Cell [10]: Transaction Date + Time
            txn_date_str = str(row[10] or "").strip().replace("\n", " ")
            date = parse_date_flexible(txn_date_str)

            # Cell [12]: VRN (vehicle registration, may contain \n)
            vrn_raw = str(row[12] or "").strip().replace("\n", "")
            vehicle_number = normalize_vehicle_number(vrn_raw) if vrn_raw else header_vehicle

            return TollTransaction(
                toll_plaza_name=plaza_name,
                toll_plaza_code=plaza_code if plaza_code else None,
                toll_plaza_code_source="direct" if plaza_code else None,
                vehicle_number=vehicle_number,
                vehicle_number_raw=vrn_raw or header_vehicle,
                amount=amount,
                date=date,
                source="fastag",
                source_file=os.path.basename(file_path),
                confidence="high",
                needs_review=date is None,
                review_reason="date_parse_failed" if date is None else None,
            )

        except Exception:
            return None

    def _clean_plaza_name_kotak(self, desc: str) -> str:
        """
        Clean plaza name from Kotak format description cell.
        
        Input: "Plaza\\nName:\\nDuhai" or "Plaza\\nName:\\nBilakbarpur"
        Output: "Duhai" or "Bilakbarpur"
        """
        # Remove "Plaza", "Name:", newlines
        cleaned = desc.replace("\n", " ")
        cleaned = re.sub(r'Plaza\s*Name\s*:\s*', '', cleaned, flags=re.IGNORECASE)
        cleaned = cleaned.strip()
        return cleaned

    def _extract_header_vehicle_kotak(self, page) -> str:
        """Extract vehicle number from Vehicle Summary table on first page."""
        tables = page.extract_tables()
        for table in tables:
            if not table or len(table) < 2:
                continue
            # Look for Vehicle Summary table (has "Vehicle Number" header)
            header = table[0]
            if not header:
                continue
            header_str = " ".join(str(h or "") for h in header)
            if "Vehicle" in header_str and ("Number" in header_str or "Summary" in header_str):
                # Data rows
                for row in table[1:]:
                    if row and len(row) >= 3:
                        # Vehicle number is typically 3rd column
                        for cell in row:
                            cell_str = str(cell or "").strip()
                            if re.match(r'^[A-Z]{2}\d', cell_str):
                                return normalize_vehicle_number(cell_str)
        return ""

    # --- STATEMENT OF ACCOUNT variant ---

    def _parse_statement_of_account(self, pdf, file_path: str) -> list[TollTransaction]:
        """
        Parse the STATEMENT OF ACCOUNT variant.
        
        Table structure (9 columns):
        [0] Reader date time
        [1] Processed date time
        [2] Unique Transaction ID
        [3] Plaza Name
        [4] Plaza ID
        [5] Activity ("Toll Debit" / "Pool to Tag Autopay")
        [6] Credit
        [7] Debit (actual toll amount)
        [8] Closing TAG Balance
        
        Only process rows where Activity = "Toll Debit".
        Skip "Pool to Tag Autopay" rows (duplicate wallet entries).
        """
        transactions = []

        # Extract vehicle from header
        first_text = pdf.pages[0].extract_text() or ""
        vehicle_raw = self._extract_vehicle_soa(first_text)
        vehicle_number = normalize_vehicle_number(vehicle_raw) if vehicle_raw else ""

        for page in pdf.pages:
            tables = page.extract_tables()
            if not tables:
                continue

            for table in tables:
                if not table or len(table) < 2:
                    continue

                # Find the transaction table (has "Plaza Name" or "Activity" in header)
                header = table[0]
                header_str = " ".join(str(h or "").replace("\n", " ") for h in header)
                if "Plaza" not in header_str and "Activity" not in header_str:
                    continue

                # Detect column indices from header
                col_map = self._detect_soa_columns(header)
                if not col_map:
                    continue

                # Process data rows
                for row in table[1:]:
                    if not row or len(row) < 5:
                        continue

                    txn = self._parse_soa_row_v2(row, col_map, vehicle_number, vehicle_raw, file_path)
                    if txn:
                        transactions.append(txn)

        return transactions

    def _detect_soa_columns(self, header: list) -> Optional[dict]:
        """Detect column indices from the SOA table header."""
        col_map = {}
        for i, cell in enumerate(header):
            cell_str = str(cell or "").replace("\n", " ").lower().strip()
            if "reader" in cell_str and "date" in cell_str:
                col_map["date"] = i
            elif "processed" in cell_str and "date" in cell_str:
                col_map["processed_date"] = i
            elif "plaza name" in cell_str:
                col_map["plaza_name"] = i
            elif "plaza id" in cell_str:
                col_map["plaza_id"] = i
            elif "activity" in cell_str:
                col_map["activity"] = i
            elif cell_str == "debit" or (cell_str.startswith("debit") and "closing" not in cell_str):
                col_map["debit"] = i
            elif cell_str == "credit" or cell_str.startswith("credit"):
                col_map["credit"] = i

        # Fallback: if we didn't find debit column by name, infer from position
        if "debit" not in col_map and "activity" in col_map:
            # Debit is typically 2 columns after Activity (Activity, Credit, Debit)
            col_map["debit"] = col_map["activity"] + 2

        if "plaza_name" not in col_map:
            # Try to find a column with text content that looks like names
            for i, cell in enumerate(header):
                cell_str = str(cell or "").replace("\n", " ").lower().strip()
                if "plaza" in cell_str and "id" not in cell_str:
                    col_map["plaza_name"] = i
                    break

        return col_map if ("debit" in col_map or "plaza_name" in col_map) else None

    def _parse_soa_row_v2(self, row: list, col_map: dict,
                           vehicle_number: str, vehicle_raw: str,
                           file_path: str) -> Optional[TollTransaction]:
        """Parse a row from STATEMENT OF ACCOUNT using detected column mapping."""
        try:
            # Check activity — only process "Toll Debit" rows
            if "activity" in col_map:
                activity = str(row[col_map["activity"]] or "").strip().replace("\n", " ")
                if "Toll Debit" not in activity:
                    return None
            else:
                # Without activity column, check if any cell has "Toll Debit"
                has_toll_debit = any("Toll Debit" in str(c or "") for c in row)
                if not has_toll_debit:
                    return None

            # Extract plaza name
            plaza_name = ""
            if "plaza_name" in col_map:
                plaza_name = str(row[col_map["plaza_name"]] or "").strip().replace("\n", " ")

            # Extract plaza code/ID
            plaza_code = ""
            if "plaza_id" in col_map:
                plaza_code = str(row[col_map["plaza_id"]] or "").strip().replace("\n", "")

            # Extract debit amount
            debit_str = str(row[col_map["debit"]] or "").strip().replace("\n", "")
            amount = parse_amount(debit_str)
            if not amount or amount <= 0:
                return None

            # Extract date (prefer reader date time)
            date = None
            date_col = col_map.get("date", col_map.get("processed_date", 0))
            date_str = str(row[date_col] or "").strip().replace("\n", " ")
            date = parse_date_flexible(date_str)

            return TollTransaction(
                toll_plaza_name=plaza_name,
                toll_plaza_code=plaza_code if plaza_code else None,
                toll_plaza_code_source="direct" if plaza_code else None,
                vehicle_number=vehicle_number,
                vehicle_number_raw=vehicle_raw,
                amount=amount,
                date=date,
                source="fastag",
                source_file=os.path.basename(file_path),
                confidence="high",
                needs_review=not plaza_name or date is None,
                review_reason="plaza_name_empty" if not plaza_name else ("date_parse_failed" if date is None else None),
            )
        except Exception:
            return None

    def _extract_vehicle_soa(self, text: str) -> str:
        """Extract vehicle number from STATEMENT OF ACCOUNT header."""
        # Pattern: "VRN/Chassis No" followed by vehicle number
        match = re.search(r'VRN/?Chassis\s*No\s*[:\s]*([A-Z0-9]+)', text, re.IGNORECASE)
        if match:
            return match.group(1).strip()

        # Fallback: Look for any vehicle registration pattern near top
        match = re.search(r'\b([A-Z]{2}\d{2}[A-Z]{1,3}\d{1,5})\b', text[:500])
        if match:
            return match.group(1)

        return ""
