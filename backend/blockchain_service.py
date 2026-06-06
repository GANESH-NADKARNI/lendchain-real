"""
LendChain — Real Blockchain Service
Makes actual on-chain calls via Web3.py.
All state-changing actions send real signed transactions.
"""

import os, json, time, logging
from pathlib import Path
from typing  import Optional, Tuple
from web3    import Web3
from web3.middleware import ExtraDataToPOAMiddleware

log = logging.getLogger("blockchain")

# ─── Load ABIs & Addresses from deploy output ─────────────────
_BASE = Path(__file__).parent / "contracts"

def _load(filename: str):
    p = _BASE / filename
    if not p.exists():
        raise FileNotFoundError(
            f"{filename} not found.\n"
            "Run: cd contracts && npx hardhat run scripts/deploy.js --network localhost"
        )
    return json.loads(p.read_text())


class BlockchainService:
    """
    Wraps Web3.py to call KYCRegistry + LendChain contracts.
    Uses unlocked Hardhat accounts locally; private keys on testnet.
    """

    def __init__(self):
        dep = _load("deployment.json")
        kyc_abi = _load("KYCRegistry.abi.json")
        lc_abi  = _load("LendChain.abi.json")

        rpc = os.getenv("RPC_URL", "http://127.0.0.1:8545")
        self.w3 = Web3(Web3.HTTPProvider(rpc))
        self.w3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)

        if not self.w3.is_connected():
            raise ConnectionError(f"Cannot connect to node at {rpc}.\nIs 'npx hardhat node' running?")

        self.kyc = self.w3.eth.contract(
            address=Web3.to_checksum_address(dep["KYCRegistry"]),
            abi=kyc_abi
        )
        self.lc = self.w3.eth.contract(
            address=Web3.to_checksum_address(dep["LendChain"]),
            abi=lc_abi
        )

        self.deployer = Web3.to_checksum_address(dep["deployer"])
        self.oracle   = Web3.to_checksum_address(dep["oracle"])
        self.admin    = Web3.to_checksum_address(dep["admin"])

        # Private keys (for testnet; Hardhat uses unlocked accounts)
        self._oracle_key   = os.getenv("ORACLE_PRIVATE_KEY")
        self._deployer_key = os.getenv("DEPLOYER_PRIVATE_KEY")

        log.info(f"✅ BlockchainService ready | chain={self.w3.eth.chain_id} | LendChain={self.lc.address[:10]}…")

    # ─── TX HELPER ──────────────────────────────────────────────

    def _send(self, fn, sender: str, value_wei: int = 0, private_key: Optional[str] = None) -> dict:
        """
        Build, sign (if key given) or send directly (Hardhat unlocked).
        Returns receipt dict.
        """
        nonce = self.w3.eth.get_transaction_count(sender)
        tx    = fn.build_transaction({
            "from":     sender,
            "nonce":    nonce,
            "gas":      300_000,
            "gasPrice": self.w3.eth.gas_price,
            "value":    value_wei,
        })

        if private_key:
            signed  = self.w3.eth.account.sign_transaction(tx, private_key)
            tx_hash = self.w3.eth.send_raw_transaction(signed.raw_transaction)
        else:
            # Hardhat unlocked account — no key needed
            tx_hash = self.w3.eth.send_transaction(tx)

        receipt = self.w3.eth.wait_for_transaction_receipt(tx_hash, timeout=60)
        return {
            "tx_hash":      receipt.transactionHash.hex(),
            "block":        receipt.blockNumber,
            "gas_used":     receipt.gasUsed,
            "status":       "SUCCESS" if receipt.status == 1 else "FAILED",
        }

    # ─── KYC ────────────────────────────────────────────────────

    def register_kyc(self, user_address: str, kyc_hash_hex: str) -> dict:
        """
        Register KYC hash on-chain.
        Called by backend after user submits form — uses admin account
        to pay gas on behalf of user (in a real app user signs via MetaMask).
        """
        addr    = Web3.to_checksum_address(user_address)
        b32     = bytes.fromhex(kyc_hash_hex.replace("0x", "").ljust(64, "0"))
        fn      = self.kyc.functions.registerIdentity(b32)
        return self._send(fn, addr, private_key=None)  # user must sign via MetaMask in prod

    def verify_kyc_onchain(self, user_address: str, level: int = 2) -> dict:
        """Admin verifies KYC on-chain."""
        addr = Web3.to_checksum_address(user_address)
        fn   = self.kyc.functions.verifyIdentity(addr, level)
        return self._send(fn, self.admin, private_key=self._deployer_key)

    def is_kyc_verified(self, address: str) -> bool:
        return self.kyc.functions.isVerified(
            Web3.to_checksum_address(address)
        ).call()

    def get_kyc_identity(self, address: str) -> dict:
        raw = self.kyc.functions.identities(
            Web3.to_checksum_address(address)
        ).call()
        return {
            "kyc_hash":      "0x" + raw[0].hex(),
            "is_verified":   raw[1],
            "level":         raw[2],
            "verified_at":   raw[3],
            "expires_at":    raw[4],
        }

    # ─── CREDIT SCORE ───────────────────────────────────────────

    def set_credit_score(self, borrower_address: str, score: int) -> dict:
        """Oracle pushes ML credit score on-chain."""
        addr = Web3.to_checksum_address(borrower_address)
        fn   = self.lc.functions.setCreditScore(addr, score)
        return self._send(fn, self.oracle, private_key=self._oracle_key)

    def get_credit_score(self, address: str) -> int:
        b = self.lc.functions.getBorrower(
            Web3.to_checksum_address(address)
        ).call()
        return b[1]  # creditScore field

    # ─── BORROWER ───────────────────────────────────────────────

    def get_borrower(self, address: str) -> dict:
        raw = self.lc.functions.getBorrower(
            Web3.to_checksum_address(address)
        ).call()
        return {
            "wallet":         raw[0],
            "credit_score":   raw[1],
            "total_borrowed": self.w3.from_wei(raw[2], "ether"),
            "total_repaid":   self.w3.from_wei(raw[3], "ether"),
            "active_loans":   raw[4],
            "completed_loans":raw[5],
            "default_count":  raw[6],
            "blacklisted":    raw[8],
        }

    def check_eligibility(self, address: str) -> dict:
        eligible, reason = self.lc.functions.isEligible(
            Web3.to_checksum_address(address)
        ).call()
        return {"eligible": eligible, "reason": reason}

    # ─── LOANS ──────────────────────────────────────────────────

    def approve_loan(self, app_id: int, amount_wei: int) -> dict:
        """Admin approves loan — ETH disbursed automatically by contract."""
        fn = self.lc.functions.approveLoan(app_id)
        return self._send(fn, self.deployer, value_wei=amount_wei, private_key=self._deployer_key)

    def reject_loan(self, app_id: int, reason: str) -> dict:
        fn = self.lc.functions.rejectLoan(app_id, reason)
        return self._send(fn, self.deployer, private_key=self._deployer_key)

    def mark_default(self, loan_id: int) -> dict:
        fn = self.lc.functions.markDefault(loan_id)
        return self._send(fn, self.deployer, private_key=self._deployer_key)

    def get_loan(self, loan_id: int) -> dict:
        raw = self.lc.functions.getLoan(loan_id).call()
        STATUS = ["PENDING","APPROVED","REJECTED","ACTIVE","REPAID","DEFAULTED","CANCELLED"]
        return {
            "id":              raw[0],
            "borrower":        raw[1],
            "principal":       str(self.w3.from_wei(raw[2], "ether")),
            "interest_rate_bps": raw[3],
            "total_repayable": str(self.w3.from_wei(raw[4], "ether")),
            "amount_repaid":   str(self.w3.from_wei(raw[5], "ether")),
            "disbursed_at":    raw[6],
            "due_date":        raw[7],
            "status":          STATUS[raw[8]] if raw[8] < len(STATUS) else "UNKNOWN",
            "purpose":         raw[9],
        }

    def get_application(self, app_id: int) -> dict:
        raw = self.lc.functions.getApplication(app_id).call()
        return {
            "id":               raw[0],
            "applicant":        raw[1],
            "requested_amount": str(self.w3.from_wei(raw[2], "ether")),
            "duration_days":    raw[3],
            "purpose":          raw[4],
            "applied_at":       raw[5],
            "processed":        raw[6],
        }

    # ─── CHAIN INFO ─────────────────────────────────────────────

    def get_chain_stats(self) -> dict:
        return {
            "chain_id":          self.w3.eth.chain_id,
            "block_number":      self.w3.eth.block_number,
            "contract_balance":  str(self.w3.from_wei(self.lc.functions.getContractBalance().call(), "ether")),
            "loan_counter":      self.lc.functions.loanCounter().call(),
            "app_counter":       self.lc.functions.appCounter().call(),
            "kyc_registry":      self.kyc.address,
            "lendchain":         self.lc.address,
        }

    def get_recent_events(self, from_block: int = 0) -> list:
        """Fetch real on-chain events."""
        events = []
        try:
            for e in self.lc.events.LoanApplicationSubmitted.get_logs(fromBlock=from_block):
                events.append({"event": "LoanApplicationSubmitted", "appId": e.args.appId,
                                "applicant": e.args.applicant, "amount": str(self.w3.from_wei(e.args.amount,"ether")),
                                "block": e.blockNumber, "tx": e.transactionHash.hex()})
            for e in self.lc.events.LoanApproved.get_logs(fromBlock=from_block):
                events.append({"event": "LoanApproved", "loanId": e.args.loanId,
                                "block": e.blockNumber, "tx": e.transactionHash.hex()})
            for e in self.lc.events.LoanFullyRepaid.get_logs(fromBlock=from_block):
                events.append({"event": "LoanFullyRepaid", "loanId": e.args.loanId,
                                "borrower": e.args.borrower,
                                "block": e.blockNumber, "tx": e.transactionHash.hex()})
            for e in self.kyc.events.IdentityVerified.get_logs(fromBlock=from_block):
                events.append({"event": "KYCVerified", "user": e.args.user, "level": e.args.level,
                                "block": e.blockNumber, "tx": e.transactionHash.hex()})
        except Exception as ex:
            log.warning(f"Event fetch error: {ex}")
        return sorted(events, key=lambda x: x["block"], reverse=True)


# ─── SINGLETON ────────────────────────────────────────────────
_svc: Optional[BlockchainService] = None

def get_blockchain() -> Optional[BlockchainService]:
    """Returns blockchain service or None if node unavailable."""
    global _svc
    if _svc is None:
        try:
            _svc = BlockchainService()
        except Exception as e:
            log.warning(f"Blockchain unavailable: {e}")
    return _svc
