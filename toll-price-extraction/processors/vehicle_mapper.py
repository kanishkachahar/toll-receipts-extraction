"""
Vehicle number → vehicle type → normalized category mapping.

Uses the vehicle_repo CSV for number→type lookup and
the vehicle_mapping dict for type→category normalization.
"""

import csv
import glob
import os
import re
from typing import Optional

from models.transaction import TollTransaction
from utils.normalizers import normalize_vehicle_number


class VehicleMapper:
    """Maps vehicle numbers to types and normalized categories."""

    # Normalized categories (from vehicle_mapping.md)
    VEHICLE_TYPE_MAPPING = {
        "Auto (Or Champion)": "3 Wheeler Commercial",
        "Mini Truck (Ace)": "LCV",
        "Trailer 46Ft": "4 to 6 Axle",
        "Van (Or Eeco)": "LCV",
        "4X2 Tractor": "4 to 6 Axle",
        "Etrio Mini Ace": "LCV",
        "Pickup Truck": "LCV",
        "Super Ace (7/7.5Ft)": "LCV",
        "Piaggio (Auto) 4.5Ft": "3 Wheeler Commercial",
        "Truck 32Ft (Mxl)": "Upto 3 Axle Vehicle",
        "2W Electric Bike": "2 Wheeler",
        "Truck 14Ft": "LCV",
        "Truck 20Ft": "Bus/Truck",
        "Truck 32Ft (Sxl)": "Bus/Truck",
        "Truck (407)": "LCV",
        "EV_ETO_3W": "3 Wheeler Commercial",
        "Truck 17Ft": "LCV",
        "Truck 24Ft": "Bus/Truck",
        "Truck 11Ft": "LCV",
        "Trailer 43Ft": "4 to 6 Axle",
        "3W_L3_EV": "3 Wheeler Commercial",
        "Trailer B-Double B 44.6": "4 to 6 Axle",
        "Omni": "LCV",
        "Truck 10Ft": "LCV",
        "Trailer B-Double A 24.2": "4 to 6 Axle",
        "EV_PIAGG_3W": "3 Wheeler Commercial",
        "EV_ALTIG_3W": "3 Wheeler Commercial",
        "Super Ace (7/7.5Ft) - Cng": "LCV",
        "Truck 9Ft": "LCV",
        # Additional types found in data that map logically
        "Truck 18Ft": "LCV",
        "Truck 19Ft": "Bus/Truck",
        "Truck 22Ft": "Bus/Truck",
    }

    def __init__(self, repo_csv_pattern: str, type_mapping_file: Optional[str] = None):
        """
        Initialize vehicle mapper.
        
        Args:
            repo_csv_pattern: Glob pattern for vehicle_repo CSV files
            type_mapping_file: Path to vehicle_mapping.md (optional, uses built-in dict)
        """
        self.vehicle_lookup: dict[str, str] = {}  # normalized_number → vehicle_type
        self._load_repo_csv(repo_csv_pattern)

        if type_mapping_file and os.path.exists(type_mapping_file):
            self._load_type_mapping(type_mapping_file)

        self.unmapped_vehicles: set[str] = set()

    def _load_repo_csv(self, pattern: str):
        """Load vehicle numbers and types from the repo CSV."""
        csv_files = glob.glob(pattern)
        if not csv_files:
            print(f"  ⚠️  No vehicle repo CSV found matching: {pattern}")
            return

        for csv_file in csv_files:
            try:
                with open(csv_file, "r", encoding="utf-8") as f:
                    reader = csv.DictReader(f)
                    for row in reader:
                        reg_num = row.get("Registration number", "").strip()
                        v_type = row.get("Vehicle Type", "").strip()
                        if reg_num and v_type:
                            normalized = normalize_vehicle_number(reg_num)
                            self.vehicle_lookup[normalized] = v_type
            except Exception as e:
                print(f"  ⚠️  Error loading vehicle repo CSV {csv_file}: {e}")

        print(f"  ✓ Loaded {len(self.vehicle_lookup)} vehicles from repo CSV")

    def _load_type_mapping(self, mapping_file: str):
        """Load additional type mappings from the .md file (if format differs)."""
        # The built-in VEHICLE_TYPE_MAPPING already covers this.
        # This method could parse updates from the .md file if needed.
        pass

    def enrich(self, transaction: TollTransaction):
        """
        Enrich a transaction with vehicle type and normalized category.
        
        Sets vehicle_type, normalized_category, and flags for review if not found.
        """
        if not transaction.vehicle_number:
            transaction.needs_review = True
            transaction.review_reason = self._append_reason(
                transaction.review_reason, "vehicle_number_empty"
            )
            return

        # Look up vehicle type
        vehicle_type = self.vehicle_lookup.get(transaction.vehicle_number)

        if vehicle_type:
            transaction.vehicle_type = vehicle_type
            # Map to normalized category
            category = self.VEHICLE_TYPE_MAPPING.get(vehicle_type)
            if category:
                transaction.normalized_category = category
            else:
                # Type found but no category mapping — flag
                transaction.normalized_category = None
                transaction.needs_review = True
                transaction.review_reason = self._append_reason(
                    transaction.review_reason,
                    f"vehicle_type_unmapped: {vehicle_type}",
                )
        else:
            # Vehicle not in repo CSV
            transaction.vehicle_type = None
            transaction.normalized_category = None
            transaction.needs_review = True
            transaction.review_reason = self._append_reason(
                transaction.review_reason, "vehicle_not_in_mapping"
            )
            self.unmapped_vehicles.add(transaction.vehicle_number)

    def get_unmapped_summary(self) -> dict:
        """Get summary of vehicles that couldn't be mapped."""
        return {
            "total_unmapped": len(self.unmapped_vehicles),
            "vehicles": sorted(self.unmapped_vehicles),
        }

    @staticmethod
    def _append_reason(existing: Optional[str], new_reason: str) -> str:
        """Append a review reason to existing reasons."""
        if existing:
            return f"{existing} | {new_reason}"
        return new_reason
