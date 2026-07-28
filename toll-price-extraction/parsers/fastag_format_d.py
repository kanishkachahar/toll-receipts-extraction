"""
Parser for FASTag Format D — Multiple sub-variants with tabular transaction data.

Covers:
1. "FASTag E-Statement" with Customer Details + Vehicle Summary + Transaction table
   Columns: Vehicle No. | Txn Time | Txn ID | Toll Plaza Name | Amount | Reader Time
   
2. "Wallet Statement Report" (HDFC Bank FASTag)
   Columns: Sr. No | Date and Time | Txn ID | Narration | Type | Amount | Vehicle No | Toll Name | Toll ID

3. "Generated on" / "Statement of Account" (simple format)
   Text rows with: Date | Txn Ref | Type | Amount | Balance | Plaza Name

4. Vehicle header + Transaction rows without formal header
   Columns: Date Time | Vehicle No | Plaza Code | Plaza Name | Txn ID | Amount

5. "VEHICLE SNO DATE TYPE IN OUT" (Trip-based format)
   Rows: Vehicle | SNO | Date | Trip at {Plaza} | Amount
"""

import re
import os
import pdfplumber
from datetime import datetime
from typing import Optional

from parsers.base import BaseParser
from models.transaction import TollTransaction
from utils.normalizers import normalize_vehicle_number, parse_amount, parse_date_flexible


class FastagFormatDParser(BaseParser):
    """Parser for additional FASTag format variants (D, E, F, and remaining unknowns)."""

    @property
    def format_name(self) -> str:
        return "FASTag Format D (Multi-variant)"

    def parse(self, file_path: str) -> list[TollTransaction]:
        """Detect sub-variant and parse accordingly."""
        try:
            with pdfplumber.open(file_path) as pdf:
                text = pdf.pages[0].extract_text() or ""

                if "Wallet Statement Report" in text or "HDFC Bank FasTag" in text:
                    return self._parse_hdfc_wallet(pdf, file_path)
                elif "FASTag E-Statement" in text:
                    return self._parse_e_statement(pdf, file_path)
                elif "FASTAG ACCOUNT SUMMARY" in text:
                    return self._parse_account_summary(pdf, file_path)
                elif "Toll Transactions Report" in text or ("TRANSACTIONID" in text and "TOLL_PLAZA_NAME" in text):
                    return self._parse_sbi_toll_report(pdf, file_path)
                elif "ICICI Bank eToll Payment" in text or ("Trip No" in text and "Location (Plaza" in text):
                    return self._parse_icici_etoll(pdf, file_path)
                elif "Generated on" in text and "Statement of Account" in text:
                    return self._parse_generated_soa(pdf, file_path)
                elif "VEHICLE" in text and "SNO" in text and "Trip at" in text:
                    return self._parse_trip_format(pdf, file_path)
                elif "Transaction Details" in text and "Toll Txn" in text:
                    return self._parse_noheader_kotak(pdf, file_path)
                elif "Plaza Code" in text or "Plaza Name:" in text:
                    return self._parse_plain_transactions(pdf, file_path)
                else:
                    return self._parse_generic(pdf, file_path)

        except Exception as e:
            print(f"  ⚠️  Error parsing Format D file {os.path.basename(file_path)}: {e}")
            return []

    def _parse_e_statement(self, pdf, file_path: str) -> list[TollTransaction]:
        """
        Parse 'FASTag E-Statement' format — handles multiple sub-variants:
        
        Variant 1 (simple): Vehicle No | Txn Time | Txn ID | Toll Plaza Name | Amount | Reader Time
        Variant 2 (ICICI Bank): Date & Time | Activity | Unique Transaction ID | Transaction Description | Amount(CR) | Amount(DR)
        
        Both use table extraction. Detected by checking header row content.
        """
        transactions = []

        for page in pdf.pages:
            tables = page.extract_tables()
            for table in tables:
                if not table or len(table) < 2:
                    continue

                # Find header row
                header_idx = None
                for idx, row in enumerate(table):
                    row_str = " ".join(str(c or "").replace("\n", " ") for c in row).lower()
                    if ("date" in row_str and ("amount" in row_str or "debit" in row_str or "(dr)" in row_str)):
                        # Exclude non-toll tables: "Load by UPI", "CUG Payment", etc.
                        if any(kw in row_str for kw in ["convenience", "gst", "gross amount", "net amount"]):
                            continue
                        header_idx = idx
                        break
                    if "vehicle" in row_str and ("txn" in row_str or "toll" in row_str) and "plaza" in row_str:
                        header_idx = idx
                        break

                if header_idx is None:
                    continue

                # Detect columns from header
                header = table[header_idx]
                col_map = {}
                for i, cell in enumerate(header):
                    cell_str = str(cell or "").replace("\n", " ").lower().strip()
                    if "date" in cell_str and "time" in cell_str and "reader" not in cell_str and "plaza" not in cell_str:
                        col_map.setdefault("date", i)
                    elif "txn time" in cell_str:
                        col_map["date"] = i
                    elif "vehicle" in cell_str or "licence" in cell_str or "plate" in cell_str:
                        col_map["vehicle"] = i
                    elif "transaction description" in cell_str or ("toll plaza" in cell_str and "reader" not in cell_str):
                        col_map["description"] = i
                    elif "activity" in cell_str:
                        col_map["activity"] = i
                    elif ("(dr)" in cell_str or cell_str.startswith("amount") and "(cr)" not in cell_str) and "credit" not in cell_str:
                        col_map["debit"] = i
                    elif "plaza code" in cell_str:
                        col_map["plaza_code"] = i

                # If no explicit debit column found, use last column
                if "debit" not in col_map:
                    col_map["debit"] = len(header) - 1

                # Process data rows — first check if DR column has actual values
                # Some ICICI PDFs have DR=None in table but amounts visible in raw text
                has_null_dr = False
                toll_rows_indices = []
                for row_idx, row in enumerate(table[header_idx + 1:]):
                    if not row or len(row) < 4:
                        continue
                    first_cell = str(row[0] or "").strip()
                    if re.match(r'^[A-Z]{2}\d', first_cell) and all(not row[i] for i in range(1, min(4, len(row)))):
                        continue
                    if "total" in first_cell.lower():
                        continue
                    # Check if this is a TOLL/Trip row
                    activity_col = col_map.get("activity")
                    if activity_col is not None:
                        activity = str(row[activity_col] or "").strip()
                        if activity == "TOLL":
                            dr_val = row[col_map["debit"]] if "debit" in col_map and col_map["debit"] < len(row) else None
                            if dr_val is None or str(dr_val).strip() == "":
                                has_null_dr = True
                            toll_rows_indices.append(row_idx)

                # If DR column is null, extract amounts from raw text
                text_amounts = []
                if has_null_dr:
                    page_text = page.extract_text() or ""
                    amount_pattern = re.compile(r'TOLL.*?0\.00\s+(\d+\.\d{2})')
                    text_amounts = [float(m.group(1)) for m in amount_pattern.finditer(page_text)]

                # Process data rows
                vehicle_number = ""
                toll_row_counter = 0
                for row in table[header_idx + 1:]:
                    if not row or len(row) < 4:
                        continue

                    # Check for vehicle identifier row (e.g., "CG04PM8953 - 37238150")
                    first_cell = str(row[0] or "").strip()
                    vehicle_match = re.match(r'^([A-Z]{2}\d{1,2}[A-Z]{0,3}\d{1,5})', first_cell)
                    if vehicle_match and all(not row[i] for i in range(1, min(4, len(row)))):
                        vehicle_number = normalize_vehicle_number(vehicle_match.group(1))
                        continue

                    # Skip total/summary rows
                    if "total" in first_cell.lower():
                        continue

                    # Skip rows without a valid date
                    date_str = str(row[col_map.get("date", 0)] or "").strip().replace("\n", " ")
                    if not re.search(r'\d{2}[-/]\d{2}[-/]\d{4}', date_str) and not re.search(r'\d{4}-\d{2}-\d{2}', date_str):
                        continue

                    # Skip non-toll activities (Payment, Recharge, UPI, etc.)
                    if "activity" in col_map:
                        activity_val = str(row[col_map["activity"]] or "").strip()
                        if activity_val in ("Payment", "Recharge", "Credit"):
                            continue
                    # Also check description for non-toll markers
                    if "description" in col_map:
                        desc_check = str(row[col_map["description"]] or "").strip().lower()
                        if any(kw in desc_check for kw in ["payment through", "bharat bill pay", "upi p2p", "received payment", "recharge", "upi"]):
                            continue

                    date = parse_date_flexible(date_str)

                    # Get vehicle from row if available
                    if "vehicle" in col_map:
                        row_vehicle = str(row[col_map["vehicle"]] or "").strip().replace("\n", "")
                        if row_vehicle and re.match(r'[A-Z]{2}\d', row_vehicle):
                            vehicle_number = normalize_vehicle_number(row_vehicle)

                    # Get plaza name from description
                    plaza_name = ""
                    plaza_code = None
                    if "description" in col_map:
                        desc = str(row[col_map["description"]] or "").strip().replace("\n", " ")
                        # Pattern: "Plaza Name:Kumhari- Lane ID:L7"
                        name_match = re.search(r'Plaza Name[:\s]*([^-]+?)(?:\s*-\s*Lane|\s*$)', desc)
                        if name_match:
                            plaza_name = name_match.group(1).strip()
                        # Pattern: "at Plaza ManesarTollPlaza."
                        elif "at Plaza" in desc:
                            pm = re.search(r'at Plaza\s+([A-Za-z][A-Za-z0-9\s\-\.]+)', desc)
                            if pm:
                                plaza_name = pm.group(1).strip().rstrip(".")
                        else:
                            plaza_name = desc.strip()

                    if "plaza_code" in col_map:
                        plaza_code = str(row[col_map["plaza_code"]] or "").strip().replace("\n", "")

                    # Get debit amount
                    debit_str = str(row[col_map["debit"]] or "").strip().replace("\n", "")
                    amount = parse_amount(debit_str)
                    
                    # Fallback: use amount from text if table DR is None/empty
                    if (amount is None or amount <= 0) and text_amounts and toll_row_counter < len(text_amounts):
                        amount = text_amounts[toll_row_counter]
                    toll_row_counter += 1
                    
                    if not amount or amount <= 0:
                        continue

                    transactions.append(TollTransaction(
                        toll_plaza_name=plaza_name,
                        toll_plaza_code=plaza_code if plaza_code else None,
                        toll_plaza_code_source="direct" if plaza_code else None,
                        vehicle_number=vehicle_number,
                        vehicle_number_raw=vehicle_number,
                        amount=amount,
                        date=date,
                        source="fastag",
                        source_file=os.path.basename(file_path),
                        confidence="high",
                        needs_review=not plaza_name or date is None,
                        review_reason="plaza_name_empty" if not plaza_name else ("date_parse_failed" if date is None else None),
                    ))

        return transactions

    def _parse_hdfc_wallet(self, pdf, file_path: str) -> list[TollTransaction]:
        """
        Parse HDFC Bank 'Wallet Statement Report' format using table extraction.
        
        Table columns (14):
        [0]  Sr. No
        [1]  Date and Time
        [2]  Date
        [3]  Transaction ID
        [4]  Wallet Transaction ID
        [5]  Narration ("TOLLTXN")
        [6]  Transaction Type ("DEBIT")
        [7]  Opening Balance
        [8]  Amount (toll charge)
        [9]  Closing Balance
        [10] Vehicle No
        [11] Toll Name
        [12] Toll ID
        [13] Plaza Reader Time
        """
        transactions = []

        for page in pdf.pages:
            tables = page.extract_tables()
            if not tables:
                continue

            for table in tables:
                if not table or len(table) < 3:
                    continue

                # Find the header row (contains "Sr. No" and "Toll Name")
                header_idx = None
                for idx, row in enumerate(table):
                    row_str = " ".join(str(c or "") for c in row)
                    if "Sr. No" in row_str and ("Toll Name" in row_str or "Vehicle No" in row_str):
                        header_idx = idx
                        break

                if header_idx is None:
                    continue

                # Build column map from header
                header = table[header_idx]
                col_map = {}
                for i, cell in enumerate(header):
                    cell_str = str(cell or "").strip().lower().replace("\n", " ")
                    if "date and time" in cell_str:
                        col_map["date_time"] = i
                    elif cell_str == "date":
                        col_map["date"] = i
                    elif "narration" in cell_str:
                        col_map["narration"] = i
                    elif "transaction type" in cell_str:
                        col_map["txn_type"] = i
                    elif cell_str == "amount":
                        col_map["amount"] = i
                    elif "vehicle" in cell_str:
                        col_map["vehicle"] = i
                    elif "toll name" in cell_str:
                        col_map["toll_name"] = i
                    elif "toll id" in cell_str:
                        col_map["toll_id"] = i

                # Process data rows after header
                for row in table[header_idx + 1:]:
                    if not row or len(row) < 10:
                        continue

                    txn = self._parse_hdfc_row(row, col_map, file_path)
                    if txn:
                        transactions.append(txn)

        return transactions

    def _parse_hdfc_row(self, row: list, col_map: dict, file_path: str) -> Optional[TollTransaction]:
        """Parse a single HDFC Wallet Statement row."""
        try:
            # Filter: only TOLLTXN + DEBIT rows
            narration = str(row[col_map.get("narration", 5)] or "").strip()
            txn_type = str(row[col_map.get("txn_type", 6)] or "").strip()
            if "TOLLTXN" not in narration or "DEBIT" not in txn_type:
                return None

            # Date and Time
            date_str = str(row[col_map.get("date_time", 1)] or "").strip().replace("\n", " ")
            date = parse_date_flexible(date_str)

            # Amount
            amount_str = str(row[col_map.get("amount", 8)] or "").strip().replace("\n", "")
            amount = parse_amount(amount_str)
            if not amount or amount <= 0:
                return None

            # Vehicle No
            vehicle_raw = str(row[col_map.get("vehicle", 10)] or "").strip().replace("\n", "")

            # Toll Name — handle word splits across lines (e.g. "pla\nza" → "plaza")
            toll_name_raw = str(row[col_map.get("toll_name", 11)] or "").strip()
            # Join broken words: if a line ends with lowercase and next starts with lowercase, merge without space
            toll_name_parts = toll_name_raw.split("\n")
            toll_name = toll_name_parts[0]
            for part in toll_name_parts[1:]:
                part = part.strip()
                if not part:
                    continue
                # If previous ended with lowercase letter and this starts with lowercase — merge directly
                if toll_name and toll_name[-1].islower() and part[0].islower():
                    toll_name += part
                else:
                    toll_name += " " + part
            toll_name = re.sub(r'\s+', ' ', toll_name).strip()

            # Toll ID (plaza code)
            toll_id = str(row[col_map.get("toll_id", 12)] or "").strip().replace("\n", "")

            return TollTransaction(
                toll_plaza_name=toll_name,
                toll_plaza_code=toll_id if toll_id else None,
                toll_plaza_code_source="direct" if toll_id else None,
                vehicle_number=normalize_vehicle_number(vehicle_raw),
                vehicle_number_raw=vehicle_raw,
                amount=amount,
                date=date,
                source="fastag",
                source_file=os.path.basename(file_path),
                confidence="high",
                needs_review=not toll_name or date is None,
                review_reason="toll_name_empty" if not toll_name else ("date_parse_failed" if date is None else None),
            )
        except Exception:
            return None

    def _parse_sbi_toll_report(self, pdf, file_path: str) -> list[TollTransaction]:
        """
        Parse SBI 'Toll Transactions Report' format.
        
        Table columns (10-11):
        TRANSACTIONID | AMOUNT IN RS | TRANSACTION_DATE | TRANSACTION_TIME | VEHICLENO |
        TOLL_PLAZA_ID | TOLL_PLAZA_NAME | VEHICLETRANSACTIONAT | TRANSACTIONTYPE | TRANSACTIONSTATUS | [LANEDIRECTION]
        
        Filter: Only "Debit" + "Success" rows.
        """
        transactions = []

        for page in pdf.pages:
            tables = page.extract_tables()
            for table in tables:
                if not table or len(table) < 2:
                    continue

                # Find header
                header_idx = None
                for idx, row in enumerate(table):
                    row_str = " ".join(str(c or "").replace("\n", " ") for c in row).upper()
                    if "TRANSACTIONID" in row_str and "TOLL_PLAZA" in row_str:
                        header_idx = idx
                        break

                if header_idx is None:
                    continue

                # Map columns
                header = table[header_idx]
                col_map = {}
                for i, cell in enumerate(header):
                    cell_str = str(cell or "").replace("\n", " ").upper().strip()
                    if "AMOUNT" in cell_str and "RS" in cell_str:
                        col_map["amount"] = i
                    elif "TRANSACTION_DATE" in cell_str or "TRANSACTION_DAT" in cell_str:
                        col_map["date"] = i
                    elif "TRANSACTION_TIME" in cell_str or "TRANSACTION_TIM" in cell_str:
                        col_map["time"] = i
                    elif "VEHICLENO" in cell_str:
                        col_map["vehicle"] = i
                    elif "TOLL_PLAZA_ID" in cell_str:
                        col_map["plaza_code"] = i
                    elif "TOLL_PLAZA_NAME" in cell_str:
                        col_map["plaza_name"] = i
                    elif "TRANSACTIONTYPE" in cell_str:
                        col_map["type"] = i
                    elif "TRANSACTIONSTATUS" in cell_str or "TRANSACTIONSTAT" in cell_str:
                        col_map["status"] = i

                if "amount" not in col_map or "plaza_name" not in col_map:
                    continue

                # Process rows
                for row in table[header_idx + 1:]:
                    if not row or len(row) < 6:
                        continue

                    # Filter: Debit + Success only
                    if "type" in col_map:
                        txn_type = str(row[col_map["type"]] or "").strip()
                        if "Debit" not in txn_type:
                            continue
                    if "status" in col_map:
                        status = str(row[col_map["status"]] or "").strip()
                        if "Success" not in status:
                            continue

                    # Extract fields
                    amount_str = str(row[col_map["amount"]] or "").strip().replace("\n", "")
                    amount = parse_amount(amount_str)
                    if not amount or amount <= 0:
                        continue

                    plaza_name = str(row[col_map["plaza_name"]] or "").strip().replace("\n", " ")
                    plaza_code = str(row[col_map.get("plaza_code", -1)] or "").strip().replace("\n", "") if "plaza_code" in col_map else ""
                    vehicle_raw = str(row[col_map.get("vehicle", -1)] or "").strip().replace("\n", "") if "vehicle" in col_map else ""

                    # Date
                    date_str = str(row[col_map.get("date", 0)] or "").strip().replace("\n", " ")
                    if "time" in col_map:
                        time_str = str(row[col_map["time"]] or "").strip().replace("\n", "")
                        date_str = f"{date_str} {time_str}"
                    date = parse_date_flexible(date_str)

                    transactions.append(TollTransaction(
                        toll_plaza_name=plaza_name,
                        toll_plaza_code=plaza_code if plaza_code else None,
                        toll_plaza_code_source="direct" if plaza_code else None,
                        vehicle_number=normalize_vehicle_number(vehicle_raw),
                        vehicle_number_raw=vehicle_raw,
                        amount=amount,
                        date=date,
                        source="fastag",
                        source_file=os.path.basename(file_path),
                        confidence="high",
                        needs_review=not plaza_name or date is None,
                        review_reason="plaza_name_empty" if not plaza_name else ("date_parse_failed" if date is None else None),
                    ))

        return transactions

    def _parse_icici_etoll(self, pdf, file_path: str) -> list[TollTransaction]:
        """
        Parse ICICI Bank eToll Payment History format.
        
        Table columns (6):
        Trip No. | Trip Date | Location (Plaza - Lane) | Licence Plate No. | Tag Serial No. | Toll Amount (Rs.)
        """
        transactions = []

        for page in pdf.pages:
            tables = page.extract_tables()
            for table in tables:
                if not table or len(table) < 2:
                    continue

                # Find header
                header_idx = None
                for idx, row in enumerate(table):
                    row_str = " ".join(str(c or "").replace("\n", " ") for c in row).lower()
                    if "trip" in row_str and ("location" in row_str or "plaza" in row_str) and "amount" in row_str:
                        header_idx = idx
                        break

                if header_idx is None:
                    continue

                # Map columns
                header = table[header_idx]
                col_map = {}
                for i, cell in enumerate(header):
                    cell_str = str(cell or "").replace("\n", " ").lower().strip()
                    if "trip date" in cell_str:
                        col_map["date"] = i
                    elif "location" in cell_str or "plaza" in cell_str:
                        col_map["plaza"] = i
                    elif "licence" in cell_str or "plate" in cell_str:
                        col_map["vehicle"] = i
                    elif "amount" in cell_str or "toll" in cell_str:
                        col_map["amount"] = i

                if "amount" not in col_map or "plaza" not in col_map:
                    continue

                # Process rows
                for row in table[header_idx + 1:]:
                    if not row or len(row) < 4:
                        continue

                    # Skip total rows
                    first_cell = str(row[0] or "").strip().lower()
                    if "total" in first_cell:
                        continue

                    amount_str = str(row[col_map["amount"]] or "").strip().replace("\n", "")
                    amount = parse_amount(amount_str)
                    if not amount or amount <= 0:
                        continue

                    # Plaza: "RajchandrapurTollPlaza" or "VidhyasagarSetuTollPlaza"
                    plaza_name = str(row[col_map["plaza"]] or "").strip().replace("\n", " ")

                    vehicle_raw = str(row[col_map.get("vehicle", -1)] or "").strip().replace("\n", "") if "vehicle" in col_map else ""

                    date_str = str(row[col_map.get("date", 0)] or "").strip().replace("\n", " ")
                    date = parse_date_flexible(date_str)

                    transactions.append(TollTransaction(
                        toll_plaza_name=plaza_name,
                        toll_plaza_code=None,
                        toll_plaza_code_source=None,
                        vehicle_number=normalize_vehicle_number(vehicle_raw),
                        vehicle_number_raw=vehicle_raw,
                        amount=amount,
                        date=date,
                        source="fastag",
                        source_file=os.path.basename(file_path),
                        confidence="high",
                        needs_review=not plaza_name or date is None,
                        review_reason="plaza_name_empty" if not plaza_name else ("date_parse_failed" if date is None else None),
                    ))

        return transactions

    def _parse_account_summary(self, pdf, file_path: str) -> list[TollTransaction]:
        """
        Parse 'FASTAG ACCOUNT SUMMARY' format (BlackBuck / IDFC First Bank).
        
        Multiple table variants:
        
        Variant A (7 cols): Processing Time | Transaction Time | Nature (C/D) | Amount | Closing Balance | Description | Transaction ID
        Variant B (6 cols): Transaction Time | Nature (C/D) | Amount | Closing Balance | Description | Transaction ID
        Variant C (text-based): "Issuer Debit Transaction for toll fare - CODE - PLAZA" in raw text
        
        Description patterns:
        - "Toll Payment at {Plaza Name} - {State}"
        - "Issuer Debit Transaction for toll fare - {CODE} - {Plaza Name}"
        - "Issuer Debit Transaction for toll fare -\n{CODE} - {Plaza Name}"
        
        Filter: Only "Debit" rows (skip "Credit" / "FasTag Recharge")
        """
        transactions = []

        # Extract vehicle from header
        full_text = ""
        for page in pdf.pages:
            t = page.extract_text()
            if t:
                full_text += t + "\n"

        vehicle_match = re.search(r'Truck Number\s*:\s*([A-Z0-9]+)', full_text)
        vehicle_raw = vehicle_match.group(1) if vehicle_match else ""
        vehicle_number = normalize_vehicle_number(vehicle_raw)

        # Try table extraction first
        for page in pdf.pages:
            tables = page.extract_tables()
            for table in tables:
                if not table or len(table) < 3:
                    continue

                # Find header row
                header_idx = None
                for idx, row in enumerate(table):
                    row_str = " ".join(str(c or "").replace("\n", " ").lower() for c in row)
                    if "nature" in row_str and ("amount" in row_str or "description" in row_str):
                        header_idx = idx
                        break
                    if "processing" in row_str and "time" in row_str and "description" in row_str:
                        header_idx = idx
                        break

                if header_idx is None:
                    continue

                # Detect columns
                header = table[header_idx]
                col_map = {}
                for i, cell in enumerate(header):
                    cell_str = str(cell or "").replace("\n", " ").lower().strip()
                    if "processing" in cell_str and "time" in cell_str:
                        col_map["proc_time"] = i
                    elif "transaction" in cell_str and "time" in cell_str:
                        col_map["txn_time"] = i
                    elif cell_str == "time" or ("time" in cell_str and "transaction" not in cell_str and "processing" not in cell_str):
                        col_map.setdefault("time", i)
                    elif "nature" in cell_str:
                        col_map["nature"] = i
                    elif cell_str == "amount":
                        col_map["amount"] = i
                    elif "description" in cell_str:
                        col_map["description"] = i

                if "amount" not in col_map or "description" not in col_map:
                    continue

                # Use first available time column for date
                date_col = col_map.get("proc_time", col_map.get("txn_time", col_map.get("time", 0)))

                # Process rows
                for row in table[header_idx + 1:]:
                    if not row or len(row) < 4:
                        continue

                    # Filter: only Debit rows
                    nature_col = col_map.get("nature", 1)
                    nature = str(row[nature_col] or "").strip()
                    if "Debit" not in nature:
                        continue

                    # Get description
                    desc = str(row[col_map["description"]] or "").strip().replace("\n", " ")

                    # Skip non-toll debits (e.g., "Outside Blackbuck App Recharge Fee", "FasTag Recharge")
                    if not desc or "Recharge" in desc or "Corporate" in desc:
                        continue

                    # Extract plaza name and code from description
                    plaza_name, plaza_code = self._parse_blackbuck_description(desc)

                    # Get amount
                    amount_str = str(row[col_map["amount"]] or "").strip().replace(",", "")
                    amount = parse_amount(amount_str)
                    if not amount or amount <= 0:
                        continue

                    # Get date
                    date_str = str(row[date_col] or "").strip().replace("\n", " ")
                    date = self._parse_blackbuck_date(date_str)

                    transactions.append(TollTransaction(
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
                    ))

        # Fallback: text-based regex for the old format
        if not transactions:
            pattern = re.compile(
                r'(\d{1,2}\s+[A-Za-z]{3}\s+\d{2})\s+'
                r'Issuer Debit Transaction for toll fare\s*-\s*\n'
                r'Debit\s+(\d[\d,]*)\s+'
                r'[\d,]+\s+'
                r'[\dA-Za-z]+\s*\n'
                r'(\d{4,6})\s*-\s*'
                r'([A-Za-z][A-Za-z\s]*?)(?:\n|$)'
            )
            for match in pattern.finditer(full_text):
                date_str = match.group(1).strip()
                amount_str = match.group(2).strip().replace(",", "")
                plaza_code = match.group(3).strip()
                plaza_name = match.group(4).strip()

                date = None
                try:
                    date = datetime.strptime(date_str, "%d %b %y")
                except ValueError:
                    date = parse_date_flexible(date_str)

                amount = parse_amount(amount_str)
                if amount and amount > 0:
                    transactions.append(TollTransaction(
                        toll_plaza_name=plaza_name,
                        toll_plaza_code=plaza_code,
                        toll_plaza_code_source="direct",
                        vehicle_number=vehicle_number,
                        vehicle_number_raw=vehicle_raw,
                        amount=amount,
                        date=date,
                        source="fastag",
                        source_file=os.path.basename(file_path),
                        confidence="high",
                        needs_review=not plaza_name or date is None,
                        review_reason="plaza_name_empty" if not plaza_name else ("date_parse_failed" if date is None else None),
                    ))

        return transactions

    def _parse_blackbuck_description(self, desc: str) -> tuple[str, str]:
        """
        Extract plaza name and code from BlackBuck description variants.
        
        Patterns:
        - "Toll Payment at Rajchandrapur Toll Plaza - West Bengal" → ("Rajchandrapur Toll Plaza", "")
        - "Toll Payment at Medchal - Telangana" → ("Medchal", "")
        - "Issuer Debit Transaction for toll fare - 540012 - Mulund(EEH)" → ("Mulund(EEH)", "540012")
        - "Trip is posted to Tag Account No...at Plaza ManesarTollPlaza." → ("ManesarTollPlaza", "")
        """
        plaza_name = ""
        plaza_code = ""

        # Pattern 1: "Toll Payment at {plaza} - {state}"
        match = re.search(r'Toll Payment at\s+(.+?)\s*-\s*[A-Z][a-z]', desc)
        if match:
            plaza_name = match.group(1).strip()
            return (plaza_name, "")

        # Pattern 2: "toll fare - CODE - PLAZA"
        match = re.search(r'toll fare\s*-\s*(\d{4,6})\s*-\s*(.+?)$', desc)
        if match:
            plaza_code = match.group(1)
            plaza_name = match.group(2).strip()
            return (plaza_name, plaza_code)

        # Pattern 3: "at Plaza {name}"
        match = re.search(r'at Plaza\s+([A-Za-z][A-Za-z\s\-\.]+)', desc)
        if match:
            plaza_name = match.group(1).strip().rstrip(".")
            return (plaza_name, "")

        # Pattern 4: "Toll Payment at {plaza}" (no state suffix)
        match = re.search(r'Toll Payment at\s+(.+?)$', desc)
        if match:
            plaza_name = match.group(1).strip()
            return (plaza_name, "")

        return (desc, "")

    def _parse_blackbuck_date(self, date_str: str) -> Optional[datetime]:
        """Parse BlackBuck date formats like '1 Mar 26 07:11 PM' or '30 Sep 25 12:48 PM'."""
        date_str = date_str.strip()

        formats = [
            "%d %b %y %I:%M %p",
            "%d %b %y %H:%M",
            "%d %b %y",
            "%d-%m-%Y %H:%M:%S",
            "%d-%m-%Y %I:%M %p",
        ]

        for fmt in formats:
            try:
                return datetime.strptime(date_str, fmt)
            except ValueError:
                continue

        return parse_date_flexible(date_str)

    def _parse_generated_soa(self, pdf, file_path: str) -> list[TollTransaction]:
        """
        Parse 'Generated on... Statement of Account' format.
        
        Table columns (7):
        [0] Transaction Date (DD/MM/YYYY HH:MM:SS)
        [1] Transaction Ref No.
        [2] Transaction Type ("Issuer Debit\nTransaction for\ntoll fare - CODE\n- PLAZA")
        [3] Debit Amount (Rs.)
        [4] Credit Amount (Rs.)
        [5] Balance (Rs.)
        [6] Plaza Name ("Irb Bhagwada -\nValsad, Gujarat")
        
        Only "Issuer Debit" rows are toll transactions. Rows with empty Transaction Type
        are credit/reload entries — skip them.
        """
        transactions = []

        # Extract vehicle from header
        first_text = pdf.pages[0].extract_text() or ""
        vehicle_match = re.search(r'Reg No\.?/?Tag ID\s*:\s*([A-Z0-9]+)', first_text)
        vehicle_raw = vehicle_match.group(1) if vehicle_match else ""
        # Validate: must look like an Indian vehicle registration (2 letters + digits)
        # Tag IDs like "EB30163" don't match typical registration patterns
        if vehicle_raw and re.match(r'^[A-Z]{2}\d{2}[A-Z]', vehicle_raw):
            vehicle_number = normalize_vehicle_number(vehicle_raw)
        else:
            # Not a valid vehicle number — leave empty, will be filled from filename
            vehicle_raw = ""
            vehicle_number = ""

        for page in pdf.pages:
            tables = page.extract_tables()
            for table in tables:
                if not table or len(table) < 2:
                    continue

                # Verify this is the transaction table (has "Transaction Date" or "Plaza Name" header)
                header = table[0]
                header_str = " ".join(str(h or "") for h in header)
                if "Transaction" not in header_str and "Plaza" not in header_str:
                    continue

                for row in table[1:]:
                    if not row or len(row) < 7:
                        continue

                    # Skip non-debit rows (empty Transaction Type = credit/reload)
                    txn_type = str(row[2] or "").strip().replace("\n", " ")
                    if "Issuer Debit" not in txn_type and "Debit" not in txn_type:
                        continue

                    # Parse date from column [0]
                    date_str = str(row[0] or "").strip().replace("\n", " ")
                    date = parse_date_flexible(date_str)

                    # Parse debit amount from column [3]
                    debit_str = str(row[3] or "").strip().replace("\n", "")
                    amount = parse_amount(debit_str)
                    if not amount or amount <= 0:
                        continue

                    # Parse Transaction Type column for plaza code (always)
                    plaza_code = None
                    txn_type_raw = str(row[2] or "").strip().replace("\n", " ")

                    # Extract plaza code from Transaction Type: "toll fare - 536476" or "toll fare - 002003"
                    code_match = re.search(r'toll fare\s*-\s*(\d{4,6})', txn_type_raw)
                    if code_match:
                        plaza_code = code_match.group(1)

                    # Parse plaza name: prefer column [6] (Plaza Name column)
                    plaza_name = str(row[6] or "").strip().replace("\n", " ") if len(row) > 6 else ""

                    # If Plaza Name column is empty, extract from Transaction Type
                    if not plaza_name:
                        # Format: "Issuer Debit Transaction for toll fare - 536476 - Jindapur Toll Plaza"
                        name_match = re.search(r'toll fare\s*-\s*\d+\s*-\s*(.+?)$', txn_type_raw)
                        if name_match:
                            plaza_name = name_match.group(1).strip()
                        else:
                            # Try: everything after last "- " that is actual text
                            parts = txn_type_raw.split(' - ')
                            for part in reversed(parts):
                                part = part.strip()
                                if part and not re.match(r'^[\d\s\-]+$', part) and 'Issuer' not in part and 'Transaction' not in part and 'toll fare' not in part:
                                    plaza_name = part
                                    break

                    transactions.append(TollTransaction(
                        toll_plaza_name=plaza_name,
                        toll_plaza_code=plaza_code,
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
                    ))

        return transactions

    def _parse_trip_format(self, pdf, file_path: str) -> list[TollTransaction]:
        """
        Parse 'VEHICLE SNO DATE TYPE IN OUT' trip format using table extraction.
        
        Table columns (6):
        [0] VEHICLE
        [1] SNO
        [2] DATE (DD-Mon-YYYY)
        [3] TYPE ("Trip at {plaza}" or "Top-Up")
        [4] IN (credit — skip these)
        [5] OUT (debit — toll amount)
        
        Skip "Top-Up" rows (not toll transactions).
        """
        transactions = []
        vehicle_number = ""

        for page in pdf.pages:
            tables = page.extract_tables()
            if not tables:
                continue

            for table in tables:
                if not table:
                    continue

                for row in table:
                    if not row or len(row) < 6:
                        continue

                    # Get vehicle from first column
                    row_vehicle = str(row[0] or "").strip().replace("\n", "")
                    if re.match(r'^[A-Z]{2}\d', row_vehicle):
                        vehicle_number = normalize_vehicle_number(row_vehicle)

                    # Get TYPE column — must be "Trip at ..."
                    type_col = str(row[3] or "").strip().replace("\n", " ")
                    if not type_col.startswith("Trip at"):
                        continue

                    # Extract plaza name from "Trip at {name}"
                    plaza_name = type_col.replace("Trip at ", "").strip().rstrip(".")

                    # Get amount from OUT column [5]
                    amount_str = str(row[5] or "").strip()
                    amount = parse_amount(amount_str)
                    if not amount or amount <= 0:
                        continue

                    # Get date from DATE column [2]
                    date_str = str(row[2] or "").strip()
                    date = None
                    try:
                        date = datetime.strptime(date_str, "%d-%b-%Y")
                    except ValueError:
                        date = parse_date_flexible(date_str)

                    transactions.append(TollTransaction(
                        toll_plaza_name=plaza_name,
                        toll_plaza_code=None,
                        toll_plaza_code_source=None,
                        vehicle_number=vehicle_number,
                        vehicle_number_raw=row_vehicle,
                        amount=amount,
                        date=date,
                        source="fastag",
                        source_file=os.path.basename(file_path),
                        confidence="high",
                        needs_review=date is None,
                        review_reason="date_parse_failed" if date is None else None,
                    ))

        return transactions

    def _parse_noheader_kotak(self, pdf, file_path: str) -> list[TollTransaction]:
        """
        Parse Kotak format that starts directly with 'Transaction Details' (no Customer Details header).
        Same structure as Format B but without the header section.
        """
        transactions = []

        for page in pdf.pages:
            tables = page.extract_tables()
            if not tables:
                continue

            for table in tables:
                if not table or len(table) < 2:
                    continue

                for row in table:
                    if not row or len(row) < 6:
                        continue

                    row_type = str(row[1] or "").strip().replace("\n", " ") if len(row) > 1 else ""
                    if "Toll Txn" not in row_type:
                        continue

                    txn = self._parse_kotak_row(row, file_path)
                    if txn:
                        transactions.append(txn)

        # If tables didn't work, try text-based extraction
        if not transactions:
            transactions = self._parse_noheader_text(pdf, file_path)

        return transactions

    def _parse_kotak_row(self, row: list, file_path: str) -> Optional[TollTransaction]:
        """Parse a Kotak-style table row."""
        try:
            plaza_code = str(row[3] or "").strip().replace("\n", "") if len(row) > 3 else ""
            plaza_desc = str(row[4] or "").strip() if len(row) > 4 else ""
            debit_str = str(row[5] or "").strip().replace("\n", "") if len(row) > 5 else ""
            txn_date_str = str(row[10] or "").strip().replace("\n", " ") if len(row) > 10 else ""
            vrn_raw = str(row[12] or "").strip().replace("\n", "") if len(row) > 12 else ""

            # Clean plaza name
            plaza_name = re.sub(r'Plaza\s*Name\s*:\s*', '', plaza_desc.replace("\n", " "), flags=re.IGNORECASE).strip()
            amount = parse_amount(debit_str)
            date = parse_date_flexible(txn_date_str)

            if not amount or amount <= 0:
                return None

            return TollTransaction(
                toll_plaza_name=plaza_name,
                toll_plaza_code=plaza_code if plaza_code else None,
                toll_plaza_code_source="direct" if plaza_code else None,
                vehicle_number=normalize_vehicle_number(vrn_raw),
                vehicle_number_raw=vrn_raw,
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

    def _parse_noheader_text(self, pdf, file_path: str) -> list[TollTransaction]:
        """Text-based parsing for no-header Kotak format."""
        transactions = []
        full_text = ""
        for page in pdf.pages:
            t = page.extract_text()
            if t:
                full_text += t + "\n"

        # Pattern: date Toll Txn ... plaza_code ... Plaza Name: ... amount ... vehicle
        pattern = re.compile(
            r'(\d{2}/\d{2}/\d{4})\s+.*?Toll Txn.*?(\d{6}).*?Plaza.*?Name:\s*(.+?)\s+'
            r'(\d+(?:\.\d+)?)\s*(?:NA)?\s+.*?'
            r'([A-Z]{2}\d{1,2}[A-Z]{0,3}\d{1,5})',
            re.DOTALL
        )

        for match in pattern.finditer(full_text):
            date_str = match.group(1)
            plaza_code = match.group(2)
            plaza_name = match.group(3).strip()
            amount_str = match.group(4)
            vehicle_raw = match.group(5)

            # Remove trailing stuff from plaza name
            plaza_name = re.split(r'\s+\d', plaza_name)[0].strip()

            date = parse_date_flexible(date_str)
            amount = parse_amount(amount_str)

            if amount and amount > 0:
                transactions.append(TollTransaction(
                    toll_plaza_name=plaza_name,
                    toll_plaza_code=plaza_code,
                    toll_plaza_code_source="direct",
                    vehicle_number=normalize_vehicle_number(vehicle_raw),
                    vehicle_number_raw=vehicle_raw,
                    amount=amount,
                    date=date,
                    source="fastag",
                    source_file=os.path.basename(file_path),
                    confidence="high",
                    needs_review=date is None,
                    review_reason="date_parse_failed" if date is None else None,
                ))

        return transactions

    def _parse_plain_transactions(self, pdf, file_path: str) -> list[TollTransaction]:
        """
        Parse format with direct transaction rows containing Plaza Code and Plaza Name.
        
        Table columns (6):
        [0] Transaction Date Time (DD-MM-YYYY HH:MM)
        [1] Licence Plate No (vehicle)
        [2] Plaza Code (6-digit)
        [3] Transaction Description ("Plaza Name:{name}- Lane ID:{lane}")
        [4] Unique Transaction ID
        [5] Amount(DR)
        """
        transactions = []

        for page in pdf.pages:
            tables = page.extract_tables()
            if not tables:
                continue

            for table in tables:
                if not table or len(table) < 2:
                    continue

                # Check if this is the right table
                header = table[0]
                header_str = " ".join(str(h or "").replace("\n", " ") for h in header)

                # Detect columns
                col_map = {}
                has_header = False
                for i, cell in enumerate(header):
                    cell_str = str(cell or "").replace("\n", " ").lower().strip()
                    if "date" in cell_str or "time" in cell_str:
                        col_map.setdefault("date", i)
                        has_header = True
                    elif "licence" in cell_str or "plate" in cell_str or "vehicle" in cell_str:
                        col_map["vehicle"] = i
                        has_header = True
                    elif "plaza code" in cell_str:
                        col_map["plaza_code"] = i
                        has_header = True
                    elif "description" in cell_str or "transaction desc" in cell_str:
                        col_map["description"] = i
                        has_header = True
                    elif "amount" in cell_str or "dr" in cell_str:
                        col_map["amount"] = i
                        has_header = True

                if not has_header:
                    continue

                # Fallback column positions for 6-column layout
                if "date" not in col_map:
                    col_map["date"] = 0
                if "vehicle" not in col_map:
                    col_map["vehicle"] = 1
                if "plaza_code" not in col_map:
                    col_map["plaza_code"] = 2
                if "description" not in col_map:
                    col_map["description"] = 3
                if "amount" not in col_map:
                    col_map["amount"] = 5 if len(header) >= 6 else len(header) - 1

                # Process data rows
                start_idx = 1 if has_header else 0
                for row in table[start_idx:]:
                    if not row or len(row) < 4:
                        continue

                    txn = self._parse_plain_txn_row(row, col_map, file_path)
                    if txn:
                        transactions.append(txn)

        return transactions

    def _parse_plain_txn_row(self, row: list, col_map: dict, file_path: str) -> Optional[TollTransaction]:
        """Parse a single row from plain transaction format."""
        try:
            # Skip summary/total rows
            first_cell = str(row[0] or "").strip().lower()
            if "total" in first_cell:
                return None
            # Check if any cell contains just "Total"
            for cell in row:
                if str(cell or "").strip().lower() == "total":
                    return None
            # Date
            date_str = str(row[col_map["date"]] or "").strip().replace("\n", " ")
            date = parse_date_flexible(date_str)

            # Vehicle
            vehicle_raw = str(row[col_map["vehicle"]] or "").strip().replace("\n", "")

            # Plaza Code
            plaza_code = str(row[col_map["plaza_code"]] or "").strip().replace("\n", "")

            # Transaction Description → extract plaza name
            # Format: "Plaza Name:Kundali- Lane ID:LANE04" or "Plaza Name:Farukhnagar- Lane ID:LANE04"
            desc = str(row[col_map["description"]] or "").strip().replace("\n", " ")
            plaza_name = self._extract_plaza_from_description(desc)

            # Amount
            amount_str = str(row[col_map["amount"]] or "").strip().replace("\n", "")
            amount = parse_amount(amount_str)

            if not amount or amount <= 0:
                return None

            return TollTransaction(
                toll_plaza_name=plaza_name,
                toll_plaza_code=plaza_code if plaza_code else None,
                toll_plaza_code_source="direct" if plaza_code else None,
                vehicle_number=normalize_vehicle_number(vehicle_raw),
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

    def _extract_plaza_from_description(self, desc: str) -> str:
        """
        Extract plaza name from Transaction Description.
        
        Formats:
        - "Plaza Name:Kundali- Lane ID:LANE04" → "Kundali"
        - "Plaza Name:BhaganTollplaza- Lane ID:LN005" → "BhaganTollplaza"
        - "Plaza Name:EPE Rasoolpur Plaza- Lane ID:14" → "EPE Rasoolpur Plaza"
        - "Plaza Name:MainplazaVillageJakhauli- Lane ID:12" → "MainplazaVillageJakhauli"
        """
        if not desc:
            return ""

        # Extract text between "Plaza Name:" and "- Lane ID:" (or end)
        match = re.search(r'Plaza Name[:\s]*([^-]+?)(?:\s*-\s*Lane|\s*$)', desc)
        if match:
            name = match.group(1).strip().rstrip('-')
            return name

        # Fallback: extract everything after "Plaza Name:"
        match = re.search(r'Plaza Name[:\s]*(.+?)(?:\s*-\s*Lane|$)', desc)
        if match:
            return match.group(1).strip()

        return desc.strip()

    def _parse_generic(self, pdf, file_path: str) -> list[TollTransaction]:
        """Last resort: try to extract any toll transactions from text."""
        transactions = []
        full_text = ""
        for page in pdf.pages:
            t = page.extract_text()
            if t:
                full_text += t + "\n"

        # Look for any pattern with toll name and amount
        # Generic: find lines with both a date and a monetary amount
        lines = full_text.split('\n')
        for line in lines:
            # Must have a date and an amount
            date_match = re.search(r'(\d{2}[-/]\d{2}[-/]\d{4})\s*(\d{2}:\d{2}(?::\d{2})?)?', line)
            amount_match = re.search(r'\b(\d+\.?\d*)\b', line)

            if not date_match or not amount_match:
                continue

            # Skip header/summary lines
            if any(kw in line.lower() for kw in ['total', 'opening', 'closing', 'balance', 'credit']):
                continue

            # Try to find vehicle and plaza
            vehicle_match = re.search(r'([A-Z]{2}\d{1,2}[A-Z]{0,3}\d{1,5})', line)
            vehicle_raw = vehicle_match.group(1) if vehicle_match else ""

            date_str = date_match.group(1)
            if date_match.group(2):
                date_str += " " + date_match.group(2)
            date = parse_date_flexible(date_str)
            amount = parse_amount(amount_match.group(1))

            if amount and amount > 5 and date:  # Minimum ₹5 toll
                transactions.append(TollTransaction(
                    toll_plaza_name="",
                    vehicle_number=normalize_vehicle_number(vehicle_raw),
                    vehicle_number_raw=vehicle_raw,
                    amount=amount,
                    date=date,
                    source="fastag",
                    source_file=os.path.basename(file_path),
                    confidence="medium",
                    needs_review=True,
                    review_reason="generic_extraction",
                ))

        return transactions

    def _parse_table_row_generic(self, row: list, file_path: str) -> Optional[TollTransaction]:
        """Parse a generic table row looking for toll transaction data."""
        row_strs = [str(c or "").strip() for c in row]
        row_text = " ".join(row_strs)

        if "TOLLTXN" not in row_text and "Toll" not in row_text:
            return None

        # Find date
        date_match = re.search(r'(\d{2}-\d{2}-\d{4})\s+(\d{2}:\d{2}:\d{2})', row_text)
        date = parse_date_flexible(f"{date_match.group(1)} {date_match.group(2)}") if date_match else None

        # Find vehicle
        vehicle_match = re.search(r'([A-Z]{2}\d{1,2}[A-Z]{0,3}\d{1,5})', row_text)
        vehicle_raw = vehicle_match.group(1) if vehicle_match else ""

        # Find amount (look for DEBIT followed by numbers)
        amount_match = re.search(r'DEBIT\s+\d+\.?\d*\s+(\d+\.?\d*)', row_text)
        if not amount_match:
            amount_match = re.search(r'(\d+\.?\d*)\s+\d+\.?\d*\s+[A-Z]{2}\d', row_text)
        amount = parse_amount(amount_match.group(1)) if amount_match else None

        if not amount or amount <= 0:
            return None

        return TollTransaction(
            toll_plaza_name="",
            vehicle_number=normalize_vehicle_number(vehicle_raw),
            vehicle_number_raw=vehicle_raw,
            amount=amount,
            date=date,
            source="fastag",
            source_file=os.path.basename(file_path),
            confidence="medium",
            needs_review=True,
            review_reason="generic_table_extraction",
        )
