"""
Toll plaza code mapper.

Builds a name→code lookup from FASTag data (which has codes),
and applies it to physical slip data (which usually doesn't).
"""

import csv
import os
from collections import Counter
from typing import Optional

from models.transaction import TollTransaction
from utils.normalizers import normalize_plaza_name


class PlazaCodeMapper:
    """Build and apply toll plaza name → code mapping."""

    def __init__(self):
        # Maps normalized_plaza_name → {code: count}
        self.name_to_codes: dict[str, Counter] = {}
        # Maps code → original plaza name (for reference)
        self.code_to_name: dict[str, str] = {}

    def build_from_transactions(self, transactions: list[TollTransaction]):
        """
        Build the name→code mapping from transactions that have both name and code.
        Uses frequency counting to handle cases where same name maps to multiple codes.
        """
        for txn in transactions:
            if txn.toll_plaza_code and txn.toll_plaza_name:
                normalized = normalize_plaza_name(txn.toll_plaza_name)
                if normalized not in self.name_to_codes:
                    self.name_to_codes[normalized] = Counter()
                self.name_to_codes[normalized][txn.toll_plaza_code] += 1
                self.code_to_name[txn.toll_plaza_code] = txn.toll_plaza_name

        print(f"  ✓ Built plaza code mapping: {len(self.name_to_codes)} unique plaza names → codes")

    def apply_to_transactions(self, transactions: list[TollTransaction]):
        """
        Apply code mapping to transactions that have a name but no code.
        Marks the source as "mapped_from_fastag".
        """
        mapped_count = 0

        for txn in transactions:
            if txn.toll_plaza_code:
                # Already has a code — ensure source is set
                if not txn.toll_plaza_code_source:
                    txn.toll_plaza_code_source = "direct"
                continue

            if not txn.toll_plaza_name:
                continue

            # Try to find code from our mapping
            normalized = normalize_plaza_name(txn.toll_plaza_name)
            code = self._get_best_code(normalized)

            if code:
                txn.toll_plaza_code = code
                txn.toll_plaza_code_source = "mapped_from_fastag"
                mapped_count += 1

        if mapped_count > 0:
            print(f"  ✓ Mapped plaza codes for {mapped_count} transactions (from FASTag data)")

    def _get_best_code(self, normalized_name: str) -> Optional[str]:
        """Get the most common code for a normalized plaza name."""
        codes = self.name_to_codes.get(normalized_name)
        if codes:
            # Return the most frequently seen code
            return codes.most_common(1)[0][0]
        return None

    def write_mapping(self, output_path: str):
        """Write the plaza name→code mapping to a CSV file."""
        os.makedirs(os.path.dirname(output_path), exist_ok=True)

        rows = []
        for normalized_name, codes in sorted(self.name_to_codes.items()):
            best_code = codes.most_common(1)[0][0]
            total_occurrences = sum(codes.values())
            original_name = self.code_to_name.get(best_code, normalized_name)

            rows.append({
                "toll_plaza_name": original_name,
                "normalized_name": normalized_name,
                "toll_plaza_code": best_code,
                "occurrences": total_occurrences,
                "alternative_codes": "; ".join(
                    f"{code}({count})" for code, count in codes.most_common()
                    if code != best_code
                ) or "",
            })

        with open(output_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(
                f,
                fieldnames=["toll_plaza_name", "normalized_name", "toll_plaza_code",
                           "occurrences", "alternative_codes"],
            )
            writer.writeheader()
            writer.writerows(rows)

        print(f"  ✓ Wrote plaza code mapping to {output_path} ({len(rows)} entries)")

    def get_stats(self) -> dict:
        """Get mapping statistics."""
        return {
            "unique_plaza_names": len(self.name_to_codes),
            "unique_codes": len(self.code_to_name),
            "ambiguous_names": sum(
                1 for codes in self.name_to_codes.values() if len(codes) > 1
            ),
        }
