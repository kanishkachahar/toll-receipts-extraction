"""
Direction detection: classify toll crossings as "single" or "return".

Algorithm:
- Group transactions by (vehicle_number, normalized_toll_plaza_name)
- Sort each group chronologically
- Walk through pairs:
  - First crossing → "single"
  - If next crossing within 24 hours → "return"
  - After a pair, next crossing starts fresh as "single"
  - If a crossing has no pair within 24h → stays "single"
"""

from collections import defaultdict
from datetime import timedelta
from typing import Optional

from models.transaction import TollTransaction
from utils.normalizers import normalize_plaza_name


class DirectionDetector:
    """Detect journey direction (single/return) for toll crossings."""

    def __init__(self, window_hours: int = 24):
        """
        Args:
            window_hours: Maximum hours between crossings to be considered return trip
        """
        self.window = timedelta(hours=window_hours)

    def classify(self, transactions: list[TollTransaction]):
        """
        Classify all transactions as single or return, modifying them in place.
        
        Logic:
        1. Group by (vehicle_number, normalized_plaza_name)
        2. Sort by date within each group
        3. Pair sequentially: first=single, second within window=return
        4. Continue pairing: third=single, fourth=return, etc.
        """
        # Group transactions
        groups: dict[tuple[str, str], list[TollTransaction]] = defaultdict(list)

        for txn in transactions:
            if not txn.date or not txn.vehicle_number:
                txn.direction = "single"  # Can't determine without date/vehicle
                continue

            key = (txn.vehicle_number, normalize_plaza_name(txn.toll_plaza_name))
            groups[key].append(txn)

        # Process each group
        for key, group_txns in groups.items():
            self._classify_group(group_txns)

    def _classify_group(self, group_txns: list[TollTransaction]):
        """Classify a group of transactions for the same vehicle+toll."""
        # Sort by date
        sorted_txns = sorted(group_txns, key=lambda t: t.date)

        i = 0
        while i < len(sorted_txns):
            # Mark first (or unpaired) as "single"
            sorted_txns[i].direction = "single"

            if i + 1 < len(sorted_txns):
                time_diff = sorted_txns[i + 1].date - sorted_txns[i].date

                if time_diff <= self.window:
                    # Within window → mark second as "return"
                    sorted_txns[i + 1].direction = "return"
                    i += 2  # Skip past the pair
                else:
                    # Outside window → next one will be a new "single"
                    i += 1
            else:
                # Last transaction, no pair possible
                i += 1

    def get_stats(self, transactions: list[TollTransaction]) -> dict:
        """Get direction classification statistics."""
        single_count = sum(1 for t in transactions if t.direction == "single")
        return_count = sum(1 for t in transactions if t.direction == "return")
        unknown_count = sum(1 for t in transactions if t.direction is None)

        return {
            "single": single_count,
            "return": return_count,
            "unknown": unknown_count,
            "total": len(transactions),
        }
