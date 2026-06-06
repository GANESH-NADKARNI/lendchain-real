"""
LendChain — KYC Service
Handles identity registration, hashing, and verification workflow.
"""

import hashlib
import json
import uuid
from datetime import datetime, timedelta
from typing import Dict, Optional, Tuple


class KYCService:
    """Manages KYC registration and verification (in-memory; swap for DB in prod)."""

    def __init__(self):
        self._identities: Dict[str, dict] = {}     # wallet → identity record
        self._hash_index: Dict[str, str]  = {}     # kyc_hash → wallet (prevents duplicates)

    # ─── REGISTRATION ──────────────────────────────────────────

    def register(self, wallet: str, name: str, email: str,
                  national_id: str, dob: str) -> Tuple[bool, dict]:
        """Register a borrower and generate their KYC hash."""

        if wallet in self._identities:
            return False, {"error": "Wallet already registered"}

        # Build KYC hash (SHA-256 of canonical document string)
        kyc_payload = json.dumps(
            {"name": name, "email": email, "national_id": national_id, "dob": dob},
            sort_keys=True
        )
        kyc_hash = "0x" + hashlib.sha256(kyc_payload.encode()).hexdigest()

        # Prevent duplicate identity submissions
        if kyc_hash in self._hash_index:
            return False, {"error": "Duplicate KYC detected — identity already registered"}

        record = {
            "wallet":        wallet,
            "name":          name,
            "email":         email,
            "kyc_hash":      kyc_hash,
            "status":        "PENDING",
            "level":         0,
            "verified_at":   None,
            "expires_at":    None,
            "verified_by":   None,
            "registered_at": datetime.utcnow().isoformat()
        }

        self._identities[wallet] = record
        self._hash_index[kyc_hash] = wallet

        return True, {
            "wallet":        wallet,
            "kyc_hash":      kyc_hash,
            "status":        "PENDING",
            "registered_at": record["registered_at"]
        }

    # ─── VERIFICATION ──────────────────────────────────────────

    def verify(self, wallet: str, level: int = 2,
               admin: str = "system") -> Tuple[bool, dict]:
        """Admin verifies a registered identity."""
        if wallet not in self._identities:
            return False, {"error": "Wallet not registered"}

        rec = self._identities[wallet]
        expires = (datetime.utcnow() + timedelta(days=365)).isoformat()

        rec["status"]      = "VERIFIED"
        rec["level"]       = level
        rec["verified_at"] = datetime.utcnow().isoformat()
        rec["expires_at"]  = expires
        rec["verified_by"] = admin

        return True, {
            "wallet":      wallet,
            "status":      "VERIFIED",
            "level":       level,
            "expires_at":  expires
        }

    def revoke(self, wallet: str, reason: str) -> Tuple[bool, dict]:
        """Revoke a verified identity."""
        if wallet not in self._identities:
            return False, {"error": "Not found"}

        self._identities[wallet]["status"] = "REVOKED"
        self._identities[wallet]["level"]  = 0
        return True, {"wallet": wallet, "status": "REVOKED", "reason": reason}

    # ─── QUERIES ───────────────────────────────────────────────

    def get(self, wallet: str) -> Optional[dict]:
        return self._identities.get(wallet)

    def is_verified(self, wallet: str) -> bool:
        rec = self._identities.get(wallet)
        if not rec or rec["status"] != "VERIFIED":
            return False
        if rec["expires_at"] and datetime.utcnow().isoformat() > rec["expires_at"]:
            return False
        return True

    def get_all(self) -> list:
        return list(self._identities.values())

    def count(self) -> int:
        return len(self._identities)
