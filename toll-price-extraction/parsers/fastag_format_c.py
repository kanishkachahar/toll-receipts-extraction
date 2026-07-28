"""
Parser for FASTag Format C — Third-party issuer format.

Structure:
    Vehicle Statement
    Business Name ... Vehicle No:-KA04AC7161
    Fastag Statement
    OpeningBalance ... ClosingBalance ... AccountSpends ... AccountLoads ...
    
    Date&Time | TransactionDate&Time | vehicleNo | TransactionDetails | TransactionID | Debit
    2025-08-01 02:41:08 | 2025-08-01 02:41:08 | KA04AC7161 | HoskoteToll Plaza | ... | 70

Key features:
    - Vehicle number in header ("Vehicle No:-XXXX")
    - Date format: YYYY-MM-DD HH:MM:SS (compact, no space between date rows)
    - Transaction details = toll plaza name
    - Debit column = amount (integer, no decimals)
    - No explicit plaza code
    - Rows may run together without clear line breaks
"""

import re
import os
import pdfplumber
from datetime import datetime
from typing import Optional

from parsers.base import BaseParser
from models.transaction import TollTransaction
from utils.normalizers import normalize_vehicle_number, parse_amount, parse_date_flexible


class FastagFormatCParser(BaseParser):
    """Parser for third-party issuer FASTag format."""

    @property
    def format_name(self) -> str:
        return "FASTag Format C (Third-party Issuer)"

    def parse(self, file_path: str) -> list[TollTransaction]:
        """Extract transactions from a Format C FASTag PDF using table extraction."""
        transactions = []

        try:
            with pdfplumber.open(file_path) as pdf:
                # Extract vehicle number from header
                vehicle_raw = self._extract_vehicle_number(pdf.pages[0])
                vehicle_number = normalize_vehicle_number(vehicle_raw) if vehicle_raw else ""

                # Process all pages using table extraction
                # First pass: find the header and column map from page 1
                master_col_map = None

                for page in pdf.pages:
                    tables = page.extract_tables()
                    if not tables:
                        continue

                    for table in tables:
                        if not table or len(table) < 2:
                            continue

                        # Check if first row is a header
                        header = table[0]
                        header_str = " ".join(str(h or "") for h in header)

                        col_map = None
                        data_start_idx = 0

                        if "Date" in header_str and ("Debit" in header_str or "Amount" in header_str):
                            # This table has a header row
                            col_map = {}
                            for i, cell in enumerate(header):
                                cell_str = str(cell or "").strip().lower()
                                if "date" in cell_str and "transaction" not in cell_str:
                                    col_map.setdefault("date", i)
                                elif "transactiondate" in cell_str.replace(" ", ""):
                                    col_map["txn_date"] = i
                                elif "vehicle" in cell_str:
                                    col_map["vehicle"] = i
                                elif "transactiondetail" in cell_str.replace(" ", "") or "details" in cell_str:
                                    col_map["plaza_name"] = i
                                elif "transactionid" in cell_str.replace(" ", ""):
                                    col_map["txn_id"] = i
                                elif "debit" in cell_str or "amount" in cell_str:
                                    col_map["debit"] = i

                            if "debit" not in col_map:
                                continue
                            master_col_map = col_map
                            data_start_idx = 1  # Skip header
                        elif master_col_map and len(header) == len(list(master_col_map.values())) + (len(table[0]) - max(master_col_map.values()) - 1):
                            # Continuation table — no header, same column count, use master map
                            col_map = master_col_map
                            data_start_idx = 0  # No header to skip
                        elif master_col_map and len(table[0]) == 6:
                            # 6-column continuation table — use master map
                            col_map = master_col_map
                            data_start_idx = 0
                        else:
                            continue

                        # Process data rows
                        for row in table[data_start_idx:]:
                            if not row or len(row) < 4:
                                continue
                            txn = self._parse_table_row(row, col_map, vehicle_number, vehicle_raw, file_path)
                            if txn:
                                transactions.append(txn)

        except Exception as e:
            print(f"  ⚠️  Error parsing Format C file {os.path.basename(file_path)}: {e}")

        return transactions

    def _parse_table_row(self, row: list, col_map: dict,
                         vehicle_number: str, vehicle_raw: str,
                         file_path: str) -> Optional[TollTransaction]:
        """Parse a single row from Format C table."""
        try:
            # Get date (compact format: "2025-08-0102:41:08" — no space between date and time)
            date_col = col_map.get("date", 0)
            date_str = str(row[date_col] or "").strip()
            # Insert space between date and time if compact: "2025-08-0102:41:08" → "2025-08-01 02:41:08"
            if len(date_str) >= 18 and date_str[10:11].isdigit():
                date_str = date_str[:10] + " " + date_str[10:]
            date = parse_date_flexible(date_str)

            # Get vehicle from row (or use header vehicle)
            if "vehicle" in col_map:
                row_vehicle = str(row[col_map["vehicle"]] or "").strip()
                if row_vehicle:
                    vehicle_number = normalize_vehicle_number(row_vehicle)
                    vehicle_raw = row_vehicle

            # Get plaza name (TransactionDetails)
            plaza_name = ""
            if "plaza_name" in col_map:
                plaza_name = str(row[col_map["plaza_name"]] or "").strip().replace("\n", " ")

            # Get debit amount (the LAST numeric column — critical!)
            debit_str = str(row[col_map["debit"]] or "").strip()
            amount = parse_amount(debit_str)

            if not amount or amount <= 0:
                return None

            return TollTransaction(
                toll_plaza_name=plaza_name,
                toll_plaza_code=None,
                toll_plaza_code_source=None,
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

    def _extract_vehicle_number(self, page) -> str:
        """Extract vehicle number from header."""
        text = page.extract_text()
        if not text:
            return ""

        # Pattern: "Vehicle No:-KA04AC7161" or "Vehicle No:- KA04AC7161"
        match = re.search(r'Vehicle\s*No\s*[:\-]+\s*([A-Z0-9]+)', text, re.IGNORECASE)
        if match:
            return match.group(1).strip()

        return ""

    def _parse_page(
        self, page, vehicle_number: str, vehicle_raw: str, file_path: str
    ) -> list[TollTransaction]:
        """Parse a page using text-based extraction (tables don't work well for this format)."""
        transactions = []
        text = page.extract_text()
        if not text:
            return transactions

        # This format has transactions as continuous text blocks.
        # Each transaction follows the pattern:
        # YYYY-MM-DDHH:MM:SS YYYY-MM-DDHH:MM:SS VEHICLENO PlazaName TRANSACTIONID AMOUNT
        #
        # But sometimes they're separated by spaces or run together.
        # Strategy: Use regex to find all transaction patterns.

        # Pattern: date + date + vehicle + plaza name + transaction ID + amount
        # The dates may have no space between date and time: "2025-08-0102:41:08"
        date_pattern = r'(\d{4}-\d{2}-\d{2}\s*\d{2}:\d{2}:\d{2})'
        
        # Find all lines/blocks that look like transactions
        # Split by the date pattern to find transaction boundaries
        lines = text.split('\n')
        
        # Alternative approach: find rows using regex on full text
        # Pattern: YYYY-MM-DD HH:MM:SS ... TollPlazaName ... Amount
        txn_pattern = re.compile(
            r'(\d{4}-\d{2}-\d{2})\s*(\d{2}:\d{2}:\d{2})\s+'  # Date + time
            r'(\d{4}-\d{2}-\d{2})\s*(\d{2}:\d{2}:\d{2})\s+'  # Transaction date + time
            r'([A-Z0-9]+)\s+'                                   # Vehicle number
            r'(.+?)\s+'                                         # Transaction details (plaza name)
            r'([\dA-Za-z_]+)\s+'                                # Transaction ID (alphanumeric)
            r'(\d+(?:\.\d+)?)'                                  # Debit amount
        )
        
        matches = txn_pattern.findall(text)
        
        if matches:
            for match in matches:
                date_str = f"{match[0]} {match[1]}"
                plaza_name = match[5].strip()
                amount_str = match[7]
                
                txn = self._create_transaction(
                    date_str, plaza_name, amount_str,
                    vehicle_number, vehicle_raw, file_path
                )
                if txn:
                    transactions.append(txn)
        else:
            # Fallback: line-by-line parsing for compact format
            transactions.extend(
                self._parse_compact_format(text, vehicle_number, vehicle_raw, file_path)
            )

        return transactions

    def _parse_compact_format(
        self, text: str, vehicle_number: str, vehicle_raw: str, file_path: str
    ) -> list[TollTransaction]:
        """
        Parse the compact format where rows run together.
        
        Example line:
        "2025-08-0102:41:08 2025-08-0102:41:08 KA04AC7161 HoskoteToll Plaza 2508011437085
        98135578_360042 70"
        """
        transactions = []

        # Pattern for compact date: "2025-08-0102:41:08"
        # Look for date followed by toll plaza name and amount
        compact_pattern = re.compile(
            r'(\d{4}-\d{2}-\d{2})(\d{2}:\d{2}:\d{2})\s+'   # Date+time (no space)
            r'(\d{4}-\d{2}-\d{2})(\d{2}:\d{2}:\d{2})\s+'   # Transaction date+time
            r'([A-Z]{2}\d{1,2}[A-Z]{0,3}\d{1,5})\s+'       # Vehicle number
            r'(.+?)\s+'                                      # Plaza name
            r'([\dA-Za-z_]+)\s+'                             # Transaction ID part 1
            r'(\d+)'                                         # Amount (last number)
        )

        # Also try splitting by date patterns
        date_split_pattern = re.compile(r'(\d{4}-\d{2}-\d{2}\d{2}:\d{2}:\d{2})')
        
        # Try to find transactions using the compact pattern
        matches = compact_pattern.findall(text)
        
        if matches:
            for match in matches:
                date_str = f"{match[0]} {match[1]}"
                plaza_name = match[5].strip()
                amount_str = match[7]
                
                txn = self._create_transaction(
                    date_str, plaza_name, amount_str,
                    vehicle_number, vehicle_raw, file_path
                )
                if txn:
                    transactions.append(txn)
        else:
            # Most compact: parse line by line looking for known patterns
            # Each transaction ends with the debit amount (a number at end of line or block)
            transactions.extend(
                self._parse_line_by_line(text, vehicle_number, vehicle_raw, file_path)
            )

        return transactions

    def _parse_line_by_line(
        self, text: str, vehicle_number: str, vehicle_raw: str, file_path: str
    ) -> list[TollTransaction]:
        """
        Last-resort line-by-line parsing for Format C.
        
        Looks for lines containing:
        - A date (YYYY-MM-DD)
        - A toll plaza name (contains "Toll" or "Plaza" or known name)
        - Ends with a number (the amount)
        """
        transactions = []
        lines = text.split('\n')
        
        # Pattern: line starts with date, contains plaza name, ends with amount
        line_pattern = re.compile(
            r'(\d{4}-\d{2}-\d{2})\s*(\d{2}:\d{2}:\d{2})\s+'  # Date
            r'.*?'                                               # Stuff in between
            r'([A-Z][A-Za-z\s]+(?:Toll|Plaza)[A-Za-z\s]*)\s+'  # Plaza name
            r'.*?'                                               # Transaction ID
            r'\s(\d+(?:\.\d+)?)\s*$'                            # Amount at end
        )

        for line in lines:
            line = line.strip()
            if not line:
                continue

            match = line_pattern.match(line)
            if match:
                date_str = f"{match.group(1)} {match.group(2)}"
                plaza_name = match.group(3).strip()
                amount_str = match.group(4)

                txn = self._create_transaction(
                    date_str, plaza_name, amount_str,
                    vehicle_number, vehicle_raw, file_path
                )
                if txn:
                    transactions.append(txn)
            else:
                # Try simpler: find date and amount on same line
                date_match = re.match(r'(\d{4}-\d{2}-\d{2})\s*(\d{2}:\d{2}:\d{2})', line)
                amount_match = re.search(r'\s(\d+(?:\.\d{2})?)\s*$', line)
                
                if date_match and amount_match:
                    date_str = f"{date_match.group(1)} {date_match.group(2)}"
                    amount_str = amount_match.group(1)
                    
                    # Extract plaza name: everything between vehicle number and transaction ID
                    # Remove date parts and amount from line to find plaza name
                    middle = line[date_match.end():amount_match.start()].strip()
                    # Remove second date if present
                    middle = re.sub(r'\d{4}-\d{2}-\d{2}\s*\d{2}:\d{2}:\d{2}', '', middle).strip()
                    # Remove vehicle number
                    middle = re.sub(r'[A-Z]{2}\d{1,2}[A-Z]{0,3}\d{1,5}', '', middle, count=1).strip()
                    # Remove transaction ID (long alphanumeric with underscores)
                    middle = re.sub(r'[\dA-Za-z]{10,}[_][\dA-Za-z]+', '', middle).strip()
                    
                    plaza_name = middle.strip()
                    if plaza_name and len(plaza_name) > 2:
                        txn = self._create_transaction(
                            date_str, plaza_name, amount_str,
                            vehicle_number, vehicle_raw, file_path
                        )
                        if txn:
                            transactions.append(txn)

        return transactions

    def _create_transaction(
        self,
        date_str: str,
        plaza_name: str,
        amount_str: str,
        vehicle_number: str,
        vehicle_raw: str,
        file_path: str,
    ) -> Optional[TollTransaction]:
        """Create a TollTransaction from parsed fields."""
        date = parse_date_flexible(date_str)
        amount = parse_amount(amount_str)

        if amount is None or amount <= 0:
            return None

        # Clean plaza name
        plaza_name = plaza_name.strip()
        if not plaza_name:
            return None

        return TollTransaction(
            toll_plaza_name=plaza_name,
            toll_plaza_code=None,
            toll_plaza_code_source=None,
            vehicle_number=vehicle_number,
            vehicle_number_raw=vehicle_raw,
            amount=amount,
            date=date,
            source="fastag",
            source_file=os.path.basename(file_path),
            confidence="high",
            needs_review=date is None,
            review_reason="date_parse_failed" if date is None else None,
        )
