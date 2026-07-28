"""
Confidence scoring and review flagging for extracted transactions.

Assigns confidence levels and flags records that need human review.
"""

from typing import Optional

from models.transaction import TollTransaction


class ConfidenceScorer:
    """Score confidence and flag records for review."""

    def score(self, transactions: list[TollTransaction]):
        """
        Apply confidence scoring and review flagging to all transactions.
        
        Rules:
        - Source "fastag" with all fields present → high confidence
        - Source "physical_slip"/"monthly_pass" from digital text → high confidence
        - Source from Vision AI → use AI's self-reported confidence
        - Missing critical fields → flag for review
        """
        for txn in transactions:
            self._score_transaction(txn)

    def _score_transaction(self, txn: TollTransaction):
        """Score a single transaction."""
        reasons = []

        # Check critical fields
        if not txn.toll_plaza_name or txn.toll_plaza_name == "EXTRACTION_FAILED":
            reasons.append("plaza_name_missing")

        if txn.amount <= 0:
            reasons.append("amount_invalid")

        if txn.date is None:
            reasons.append("date_missing")

        if not txn.vehicle_number:
            reasons.append("vehicle_number_missing")

        # Amount sanity check (Indian tolls are typically ₹20 - ₹2000)
        if txn.amount > 0 and (txn.amount < 5 or txn.amount > 5000):
            reasons.append(f"amount_unusual: {txn.amount}")

        # If there are critical issues, downgrade confidence
        if reasons:
            if txn.confidence == "high":
                txn.confidence = "medium"
            txn.needs_review = True
            existing = txn.review_reason or ""
            new_reasons = " | ".join(reasons)
            txn.review_reason = f"{existing} | {new_reasons}".strip(" | ") if existing else new_reasons

    def get_stats(self, transactions: list[TollTransaction]) -> dict:
        """Get confidence scoring statistics."""
        high = sum(1 for t in transactions if t.confidence == "high")
        medium = sum(1 for t in transactions if t.confidence == "medium")
        low = sum(1 for t in transactions if t.confidence == "low")
        review = sum(1 for t in transactions if t.needs_review)

        return {
            "high_confidence": high,
            "medium_confidence": medium,
            "low_confidence": low,
            "needs_review": review,
            "total": len(transactions),
        }
