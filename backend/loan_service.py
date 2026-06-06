"""
LendChain — Loan Service
Manages the full loan lifecycle: application → approval → repayment → default.
"""

import uuid
from datetime import datetime, timedelta
from typing import Dict, Optional, List, Tuple


# Interest rate mapping (basis points to percent)
RATE_MAP = {
    900: 3.0, 800: 5.0, 700: 8.0, 600: 12.0, 0: 18.0
}

def get_interest_rate(score: int) -> float:
    for threshold, rate in sorted(RATE_MAP.items(), reverse=True):
        if score >= threshold:
            return rate
    return 18.0


class LoanService:
    """In-memory loan management (swap storage layer for PostgreSQL in prod)."""

    def __init__(self):
        self._loans: Dict[str, dict]        = {}
        self._applications: Dict[str, dict] = {}
        self._transactions: List[dict]      = []
        self._credit_scores: Dict[str, int] = {}

    # ─── CREDIT SCORES ─────────────────────────────────────────

    def set_score(self, wallet: str, score: int) -> None:
        self._credit_scores[wallet] = max(0, min(1000, score))

    def get_score(self, wallet: str) -> Optional[int]:
        return self._credit_scores.get(wallet)

    def boost_score(self, wallet: str, delta: int = 20) -> int:
        s = self._credit_scores.get(wallet, 500)
        new_score = min(1000, s + delta)
        self._credit_scores[wallet] = new_score
        return new_score

    def penalize_score(self, wallet: str, delta: int = 100) -> int:
        s = self._credit_scores.get(wallet, 500)
        new_score = max(0, s - delta)
        self._credit_scores[wallet] = new_score
        return new_score

    # ─── APPLICATIONS ──────────────────────────────────────────

    def apply(self, wallet: str, name: str, amount: int,
              duration_days: int, purpose: str) -> Tuple[bool, dict]:

        score = self._credit_scores.get(wallet)
        if score is None:
            return False, {"error": "No credit score on record. Run ML evaluation first."}
        if score < 500:
            return False, {"error": f"Credit score {score} is below minimum (500)."}

        # Count active loans
        active = sum(1 for l in self._loans.values()
                     if l["wallet"] == wallet and l["status"] == "ACTIVE")
        if active >= 2:
            return False, {"error": "Maximum 2 concurrent active loans allowed."}

        rate       = get_interest_rate(score)
        interest   = round(amount * rate / 100)
        total      = amount + interest
        app_id     = "APP-" + uuid.uuid4().hex[:8].upper()
        due_date   = (datetime.utcnow() + timedelta(days=duration_days)).isoformat()

        app = {
            "id":            app_id,
            "wallet":        wallet,
            "name":          name,
            "amount":        amount,
            "duration_days": duration_days,
            "interest_rate": rate,
            "interest":      interest,
            "total_repayable": total,
            "purpose":       purpose,
            "credit_score":  score,
            "due_date":      due_date,
            "status":        "PENDING",
            "applied_at":    datetime.utcnow().isoformat(),
            "loan_id":       None
        }
        self._applications[app_id] = app
        self._record_tx("LOAN_APPLICATION", wallet, amount, app_id)
        return True, app

    # ─── APPROVAL ──────────────────────────────────────────────

    def approve(self, app_id: str) -> Tuple[bool, dict]:
        app = self._applications.get(app_id)
        if not app:
            return False, {"error": "Application not found"}
        if app["status"] != "PENDING":
            return False, {"error": f"Application already {app['status']}"}

        loan_id  = "LOAN-" + uuid.uuid4().hex[:8].upper()
        tx_hash  = "0x" + uuid.uuid4().hex + uuid.uuid4().hex[:32]

        loan = {
            "id":              loan_id,
            "app_id":          app_id,
            "wallet":          app["wallet"],
            "name":            app["name"],
            "amount":          app["amount"],
            "interest_rate":   app["interest_rate"],
            "interest":        app["interest"],
            "total_repayable": app["total_repayable"],
            "amount_repaid":   0,
            "purpose":         app["purpose"],
            "credit_score":    app["credit_score"],
            "due_date":        app["due_date"],
            "status":          "ACTIVE",
            "blockchain_tx":   tx_hash,
            "approved_at":     datetime.utcnow().isoformat(),
            "repaid_at":       None
        }

        self._loans[loan_id] = loan
        app["status"]  = "APPROVED"
        app["loan_id"] = loan_id

        self._record_tx("LOAN_DISBURSED", app["wallet"], app["amount"], loan_id, tx_hash)
        return True, loan

    def reject(self, app_id: str, reason: str) -> Tuple[bool, dict]:
        app = self._applications.get(app_id)
        if not app:
            return False, {"error": "Application not found"}
        app["status"]         = "REJECTED"
        app["reject_reason"]  = reason
        self._record_tx("LOAN_REJECTED", app["wallet"], app["amount"], app_id)
        return True, app

    # ─── REPAYMENT ─────────────────────────────────────────────

    def repay(self, loan_id: str, payment_amount: Optional[int] = None
              ) -> Tuple[bool, dict]:
        loan = self._loans.get(loan_id)
        if not loan:
            return False, {"error": "Loan not found"}
        if loan["status"] != "ACTIVE":
            return False, {"error": f"Loan status is {loan['status']}, not ACTIVE"}

        amount = payment_amount or loan["total_repayable"]
        tx     = "0x" + uuid.uuid4().hex + uuid.uuid4().hex[:32]

        loan["amount_repaid"] += amount
        loan["status"]         = "REPAID"
        loan["repaid_at"]      = datetime.utcnow().isoformat()
        loan["repayment_tx"]   = tx

        new_score = self.boost_score(loan["wallet"], 20)
        self._record_tx("LOAN_REPAID", loan["wallet"], amount, loan_id, tx)

        return True, {**loan, "new_credit_score": new_score}

    def mark_default(self, loan_id: str) -> Tuple[bool, dict]:
        loan = self._loans.get(loan_id)
        if not loan:
            return False, {"error": "Loan not found"}

        loan["status"]        = "DEFAULTED"
        loan["defaulted_at"]  = datetime.utcnow().isoformat()
        new_score = self.penalize_score(loan["wallet"], 150)
        self._record_tx("LOAN_DEFAULTED", loan["wallet"], loan["amount"], loan_id)

        return True, {**loan, "new_credit_score": new_score}

    # ─── QUERIES ───────────────────────────────────────────────

    def get_loan(self, loan_id: str) -> Optional[dict]:
        return self._loans.get(loan_id)

    def get_application(self, app_id: str) -> Optional[dict]:
        return self._applications.get(app_id)

    def get_all_loans(self) -> List[dict]:
        return list(self._loans.values())

    def get_all_applications(self) -> List[dict]:
        return list(self._applications.values())

    def get_transactions(self) -> List[dict]:
        return self._transactions

    def get_borrower_loans(self, wallet: str) -> List[dict]:
        return [l for l in self._loans.values() if l["wallet"] == wallet]

    def get_stats(self) -> dict:
        loans = list(self._loans.values())
        return {
            "total_loans":     len(loans),
            "active_loans":    sum(1 for l in loans if l["status"] == "ACTIVE"),
            "repaid_loans":    sum(1 for l in loans if l["status"] == "REPAID"),
            "defaulted_loans": sum(1 for l in loans if l["status"] == "DEFAULTED"),
            "pending_apps":    sum(1 for a in self._applications.values() if a["status"] == "PENDING"),
            "total_disbursed": sum(l["amount"] for l in loans if l["status"] in ["ACTIVE","REPAID"]),
            "total_repaid":    sum(l["amount_repaid"] for l in loans),
            "total_transactions": len(self._transactions)
        }

    # ─── INTERNAL ──────────────────────────────────────────────

    def _record_tx(self, tx_type: str, wallet: str, amount: int,
                   ref_id: str, tx_hash: str = None) -> None:
        import uuid as _uuid
        self._transactions.insert(0, {
            "type":      tx_type,
            "wallet":    wallet,
            "amount":    amount,
            "ref_id":    ref_id,
            "tx_hash":   tx_hash or ("0x" + _uuid.uuid4().hex * 2),
            "timestamp": datetime.utcnow().isoformat()
        })
