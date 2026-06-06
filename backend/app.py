"""
LendChain — Flask API (Real Blockchain)
────────────────────────────────────────
Every admin action (verifyKYC, setCreditScore, approveLoan, rejectLoan)
sends a real signed transaction to the Hardhat / Sepolia node via Web3.py.

User actions (registerIdentity, applyForLoan, repayLoan) are signed by
the user's MetaMask wallet in the browser — this backend just reads state.

Requirements:
  pip install flask flask-cors web3 python-dotenv

Start:
  # Terminal 1 — Hardhat node
  cd contracts && npx hardhat node

  # Terminal 2 — deploy
  cd contracts && npm run deploy:local

  # Terminal 3 — Flask API
  cd backend && python app.py
"""

import os, sys, json, hashlib, logging
from pathlib   import Path
from functools import wraps
from flask     import Flask, request, jsonify

# ── Try CORS; fall back gracefully ───────────────────────────
try:
    from flask_cors import CORS
    _has_cors = True
except ImportError:
    _has_cors = False

# ── Try Web3; warn but don't crash ────────────────────────────
try:
    from web3 import Web3
    from web3.middleware import ExtraDataToPOAMiddleware
    _has_web3 = True
except ImportError:
    _has_web3 = False

from dotenv import load_dotenv
load_dotenv()

# ─── Logging ──────────────────────────────────────────────────
logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("lendchain")

# ─── App ──────────────────────────────────────────────────────
app = Flask(__name__)
if _has_cors:
    CORS(app)
else:
    @app.after_request
    def add_cors(r):
        r.headers["Access-Control-Allow-Origin"]  = "*"
        r.headers["Access-Control-Allow-Headers"] = "Content-Type,X-Admin-Key"
        r.headers["Access-Control-Allow-Methods"] = "GET,POST,OPTIONS"
        return r

    @app.route("/<path:p>", methods=["OPTIONS"])
    def options_handler(p): return jsonify({}), 200

# ─── Contract loader ──────────────────────────────────────────
CONTRACT_DIR = Path(__file__).parent / "contracts"

def _load_contracts():
    dep_file = CONTRACT_DIR / "deployment.json"
    if not dep_file.exists():
        return None, None, None
    dep      = json.loads(dep_file.read_text())
    kyc_abi  = json.loads((CONTRACT_DIR / "KYCRegistry.abi.json").read_text())
    lc_abi   = json.loads((CONTRACT_DIR / "LendChain.abi.json").read_text())
    return dep, kyc_abi, lc_abi

# ─── Web3 connection ──────────────────────────────────────────
_w3 = _kyc = _lc = _dep = None

def _init_web3():
    global _w3, _kyc, _lc, _dep
    if not _has_web3:
        log.warning("web3 not installed — running in simulation mode. pip install web3")
        return
    dep, kyc_abi, lc_abi = _load_contracts()
    if dep is None:
        log.warning("contracts/deployment.json missing — run: npm run deploy:local")
        return
    rpc = os.getenv("RPC_URL", "http://127.0.0.1:8545")
    w3  = Web3(Web3.HTTPProvider(rpc))
    try:
        w3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)
    except Exception:
        pass
    if not w3.is_connected():
        log.warning(f"Cannot reach {rpc} — start: npx hardhat node")
        return
    _w3  = w3
    _dep = dep
    _kyc = w3.eth.contract(address=Web3.to_checksum_address(dep["KYCRegistry"]), abi=kyc_abi)
    _lc  = w3.eth.contract(address=Web3.to_checksum_address(dep["LendChain"]),   abi=lc_abi)
    log.info(f"✅ Web3 connected | chain={w3.eth.chain_id} | block={w3.eth.block_number}")
    log.info(f"   KYCRegistry : {_kyc.address}")
    log.info(f"   LendChain   : {_lc.address}")

# ─── TX helpers ───────────────────────────────────────────────
def _send_tx(fn, sender: str, value_wei: int = 0) -> dict:
    """
    Send a signed or unlocked transaction.
    On Hardhat all accounts are unlocked — no private key needed.
    On Sepolia set ORACLE_PRIVATE_KEY / DEPLOYER_PRIVATE_KEY in .env
    """
    addr  = Web3.to_checksum_address(sender)
    nonce = _w3.eth.get_transaction_count(addr)
    tx    = fn.build_transaction({
        "from":     addr,
        "nonce":    nonce,
        "gas":      400_000,
        "gasPrice": _w3.eth.gas_price,
        "value":    value_wei,
    })

    # Check for private key (Sepolia / real network)
    priv_key = os.getenv("DEPLOYER_PRIVATE_KEY") or os.getenv("ORACLE_PRIVATE_KEY")
    if priv_key and _w3.eth.chain_id != 31337:
        signed   = _w3.eth.account.sign_transaction(tx, priv_key)
        tx_hash  = _w3.eth.send_raw_transaction(signed.raw_transaction)
    else:
        # Hardhat unlocked — no key needed
        tx_hash = _w3.eth.send_transaction(tx)

    receipt = _w3.eth.wait_for_transaction_receipt(tx_hash, timeout=60)
    return {
        "tx_hash":  receipt.transactionHash.hex(),
        "block":    receipt.blockNumber,
        "gas_used": receipt.gasUsed,
        "status":   "SUCCESS" if receipt.status == 1 else "REVERTED",
    }

# ─── In-memory off-chain state (borrower names, loan cache) ───
_offchain = { "borrowers": {}, "loans": {}, "txlog": [] }

def _log_tx(tx_type, wallet, extra=None):
    _offchain["txlog"].insert(0, {"type": tx_type, "wallet": wallet,
                                   **(extra or {}), "ts": _now()})

def _now():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()

# ─── Response helpers ─────────────────────────────────────────
def ok(data, code=200):  return jsonify({"success": True,  **data}), code
def err(msg, code=400):  return jsonify({"success": False, "error": msg}), code

def _blockchain_status():
    if _w3 and _w3.is_connected():
        return {"connected": True, "chain_id": _w3.eth.chain_id,
                "block": _w3.eth.block_number, "mode": "on-chain"}
    return {"connected": False, "mode": "simulation",
            "note": "Start Hardhat node and deploy contracts"}

def _require_chain(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not (_w3 and _w3.is_connected()):
            return err("Blockchain node not reachable. Run: npx hardhat node", 503)
        return fn(*args, **kwargs)
    return wrapper


# ═══════════════════════════════════════════════════════════════
#  HEALTH & INFO
# ═══════════════════════════════════════════════════════════════

@app.route("/api/health")
def health():
    bc = _blockchain_status()
    info = {"service": "LendChain API v3", "status": "running", "blockchain": bc}
    if bc["connected"] and _lc:
        try:
            info["contracts"] = {
                "LendChain":   _lc.address,
                "KYCRegistry": _kyc.address,
                "eth_balance":  str(_w3.from_wei(_w3.eth.get_balance(_lc.address), "ether")),
                "loan_count":   _lc.functions.loanCounter().call(),
                "app_count":    _lc.functions.appCounter().call(),
            }
        except Exception as e:
            info["contracts_error"] = str(e)
    return ok(info)


@app.route("/api/chain/stats")
@_require_chain
def chain_stats():
    def _try(names, default=0):
        for n in names:
            try: return getattr(_lc.functions, n)().call()
            except Exception: pass
        return default
    bal = _w3.eth.get_balance(_lc.address)
    return ok({
        "chain_id":         _w3.eth.chain_id,
        "block_number":     _w3.eth.block_number,
        "contract_balance": str(_w3.from_wei(bal, "ether")),
        "loan_counter":     _try(["loanCounter","loanCount","totalLoans"]),
        "app_counter":      _try(["appCounter","appCount","totalApplications"]),
        "kyc_registry":     _kyc.address,
        "lendchain":        _lc.address,
    })


@app.route("/api/chain/events")
@_require_chain
def chain_events():
    from_block = int(request.args.get("from_block", 0))
    events = []

    def _safe_logs(contract, evt_name, from_blk):
        try:
            evt = getattr(contract.events, evt_name)
            return evt.get_logs(fromBlock=from_blk)
        except Exception:
            return []

    def _arg(e, *names, default=0):
        for n in names:
            v = getattr(e.args, n, None)
            if v is not None: return v
        return default

    # LendChain events — try multiple possible names
    for name in ["Applied", "LoanApplied", "AppCreated", "ApplicationCreated"]:
        for e in _safe_logs(_lc, name, from_block):
            events.append({"event":"LoanApplied",
                "appId":    _arg(e,"appId","id","applicationId"),
                "applicant":_arg(e,"applicant","borrower","user", default=""),
                "amount":   str(_w3.from_wei(_arg(e,"amount","principal"), "ether")),
                "block":e.blockNumber,"tx":e.transactionHash.hex()})

    for name in ["LoanOpened", "LoanCreated", "LoanDisbursed", "Funded"]:
        for e in _safe_logs(_lc, name, from_block):
            events.append({"event":"LoanOpened",
                "loanId":  _arg(e,"loanId","id","loan_id"),
                "borrower":_arg(e,"borrower","user","applicant", default=""),
                "amount":  str(_w3.from_wei(_arg(e,"amount","principal"), "ether")),
                "block":e.blockNumber,"tx":e.transactionHash.hex()})

    for name in ["LoanClosed", "LoanRepaid", "Repayment", "Repaid"]:
        for e in _safe_logs(_lc, name, from_block):
            events.append({"event":"LoanRepaid",
                "loanId":  _arg(e,"loanId","id","loan_id"),
                "borrower":_arg(e,"borrower","user", default=""),
                "block":e.blockNumber,"tx":e.transactionHash.hex()})

    for name in ["Defaulted", "LoanDefaulted", "Default"]:
        for e in _safe_logs(_lc, name, from_block):
            events.append({"event":"LoanDefaulted",
                "loanId":  _arg(e,"loanId","id","loan_id"),
                "borrower":_arg(e,"borrower","user", default=""),
                "block":e.blockNumber,"tx":e.transactionHash.hex()})

    for name in ["ScoreSet", "CreditScoreSet", "ScoreUpdated"]:
        for e in _safe_logs(_lc, name, from_block):
            events.append({"event":"ScoreSet",
                "borrower":_arg(e,"borrower","user", default=""),
                "score":   _arg(e,"score","creditScore","newScore"),
                "block":e.blockNumber,"tx":e.transactionHash.hex()})

    for name in ["Verified", "KYCVerified", "IdentityVerified"]:
        for e in _safe_logs(_kyc, name, from_block):
            events.append({"event":"KYCVerified",
                "user":  _arg(e,"user","wallet","addr", default=""),
                "level": _arg(e,"level","kycLevel"),
                "block":e.blockNumber,"tx":e.transactionHash.hex()})

    for name in ["Registered", "KYCRegistered", "IdentityRegistered"]:
        for e in _safe_logs(_kyc, name, from_block):
            events.append({"event":"KYCRegistered",
                "user":  _arg(e,"user","wallet","addr", default=""),
                "block":e.blockNumber,"tx":e.transactionHash.hex()})

    events.sort(key=lambda x: x["block"], reverse=True)
    return ok({"events": events, "count": len(events)})


# ═══════════════════════════════════════════════════════════════
#  KYC — read & admin verify
# ═══════════════════════════════════════════════════════════════

@app.route("/api/kyc/register", methods=["POST"])
def kyc_register():
    """
    Validates input, returns the SHA-256 hash and deployment address
    so the frontend can call KYCRegistry.registerIdentity() via MetaMask.
    The actual on-chain TX is signed by the user's wallet in the browser.
    """
    b = request.get_json(silent=True) or {}
    required = ["full_name","email","national_id","date_of_birth","wallet_address"]
    missing  = [f for f in required if not b.get(f)]
    if missing:
        return err(f"Missing fields: {', '.join(missing)}")

    wallet = b["wallet_address"].strip()
    payload = json.dumps({"name":b["full_name"],"email":b["email"],
                           "nid":b["national_id"],"dob":b["date_of_birth"]},
                         sort_keys=True)
    kyc_hash = "0x" + hashlib.sha256(payload.encode()).hexdigest()

    # Cache off-chain
    _offchain["borrowers"][wallet] = {
        "wallet": wallet, "name": b["full_name"], "email": b["email"],
        "kyc_hash": kyc_hash, "status": "PENDING", "score": None, "registered_at": _now()
    }
    _log_tx("KYC_REGISTRATION", wallet)

    return ok({
        "wallet":        wallet,
        "kyc_hash":      kyc_hash,
        "status":        "PENDING",
        "contract":      _kyc.address if _kyc else None,
        "note":          "Sign registerIdentity(kyc_hash) via MetaMask",
        "blockchain":    _blockchain_status(),
    }, 201)


@app.route("/api/kyc/verify/<wallet>", methods=["POST"])
@_require_chain
def kyc_verify(wallet):
    """Admin signs verifyIdentity() on-chain via deployer/admin account."""
    b     = request.get_json(silent=True) or {}
    level = int(b.get("level", 2))
    addr  = Web3.to_checksum_address(wallet)

    try:
        receipt = _send_tx(_kyc.functions.verifyIdentity(addr, level), _dep["admin"])
    except Exception as e:
        return err(f"On-chain TX failed: {e}")

    if wallet in _offchain["borrowers"]:
        _offchain["borrowers"][wallet]["status"] = "VERIFIED"
    _log_tx("KYC_VERIFIED", wallet, {"tx": receipt["tx_hash"]})

    return ok({"wallet": wallet, "status": "VERIFIED", "level": level,
               "on_chain_tx": receipt["tx_hash"], "block": receipt["block"],
               "blockchain": _blockchain_status()})


@app.route("/api/kyc/status/<wallet>")
def kyc_status(wallet):
    addr = Web3.to_checksum_address(wallet) if _has_web3 else wallet
    off  = _offchain["borrowers"].get(wallet, {})
    on   = {}
    if _w3 and _kyc:
        try:
            raw          = _kyc.functions.identities(addr).call()
            on_verified  = _kyc.functions.isVerified(addr).call()
            on = {"kyc_hash": "0x" + raw[0].hex(), "is_verified": raw[1],
                  "level": raw[2], "verified_at": raw[3], "expires_at": raw[4],
                  "is_verified_live": on_verified}
        except Exception as e:
            on = {"error": str(e)}
    return ok({"off_chain": off, "on_chain": on,
               "blockchain": _blockchain_status()})


@app.route("/api/kyc/all")
def kyc_all():
    borrowers = list(_offchain["borrowers"].values())
    return ok({"borrowers": borrowers, "count": len(borrowers)})


# ═══════════════════════════════════════════════════════════════
#  CREDIT SCORING — oracle pushes on-chain
# ═══════════════════════════════════════════════════════════════

def _ml_score(d: dict) -> int:
    """ML scoring — replace with joblib.load(model).predict() in production."""
    import random
    s = 500
    inc = float(d.get("monthly_income", 0))
    if   inc > 100000: s += 150
    elif inc > 50000:  s += 100
    elif inc > 25000:  s += 50
    else:              s -= 30
    emp = float(d.get("employment_years", 0))
    if   emp > 10: s += 100
    elif emp > 5:  s += 60
    elif emp > 2:  s += 30
    s -= int(d.get("past_defaults", 0)) * 80
    s += min(int(d.get("on_time_payments", 0)) * 3, 120)
    s -= int(float(d.get("debt_to_income_ratio", 0.5)) * 200)
    s -= int(d.get("existing_loans", 0)) * 15
    if not d.get("identity_verified"):               s -= 100
    if float(d.get("kyc_document_score", 1)) < 0.6: s -= 80
    if int(d.get("num_loan_applications", 1)) > 10:  s -= 60
    return max(0, min(1000, s + random.randint(-10, 10)))

def _fraud_flags(d: dict) -> list:
    f = []
    if not d.get("identity_verified"):                            f.append("IDENTITY_NOT_VERIFIED")
    if float(d.get("kyc_document_score", 1)) < 0.6:              f.append("LOW_DOCUMENT_AUTHENTICITY")
    if int(d.get("num_loan_applications", 0)) > 12:              f.append("EXCESSIVE_APPLICATIONS")
    if float(d.get("avg_application_interval_days", 60)) < 4:   f.append("RAPID_FIRE_APPLICATIONS")
    if float(d.get("debt_to_income_ratio", 0)) > 0.75:          f.append("CRITICAL_DEBT_TO_INCOME")
    if int(d.get("past_defaults", 0)) >= 2:                     f.append("MULTIPLE_PAST_DEFAULTS")
    return f

def _rate_pct(score: int) -> float:
    if score >= 900: return 3.0
    if score >= 800: return 5.0
    if score >= 700: return 8.0
    if score >= 600: return 12.0
    return 18.0


@app.route("/api/score/evaluate", methods=["POST"])
def score_evaluate():
    b      = request.get_json(silent=True) or {}
    wallet = b.get("wallet_address", "").strip()

    # Check off-chain KYC status
    if wallet:
        bdata = _offchain["borrowers"].get(wallet, {})
        if bdata.get("status") != "VERIFIED":
            # Also check on-chain
            if _w3 and _kyc:
                try:
                    if not _kyc.functions.isVerified(Web3.to_checksum_address(wallet)).call():
                        return err("KYC not verified. Verify KYC before scoring.", 403)
                except Exception:
                    pass
            else:
                return err("KYC not verified. Verify KYC first.", 403)

    score = _ml_score(b)
    flags = _fraud_flags(b)
    rate  = _rate_pct(score)
    risk  = ("VERY_LOW" if score >= 900 else "LOW" if score >= 700
             else "MEDIUM" if score >= 500 else "HIGH")

    # Oracle pushes score on-chain
    on_chain_tx = None
    if wallet and _w3 and _lc:
        try:
            addr    = Web3.to_checksum_address(wallet)
            receipt = _send_tx(_lc.functions.setCreditScore(addr, score), _dep["oracle"])
            on_chain_tx = receipt["tx_hash"]
            log.info(f"Score {score} → {wallet} | TX: {on_chain_tx}")
            _log_tx("CREDIT_SCORE_SET", wallet, {"score": score, "tx": on_chain_tx})
        except Exception as e:
            log.warning(f"Oracle TX failed: {e}")

    if wallet and wallet in _offchain["borrowers"]:
        _offchain["borrowers"][wallet]["score"] = score

    return ok({
        "credit_score":      score,
        "risk_level":        risk,
        "interest_rate_pct": rate,
        "max_loan_amount":   score * 100,
        "eligible":          score >= 500 and len(flags) == 0,
        "fraud_flags":       flags,
        "on_chain_tx":       on_chain_tx,
        "blockchain":        _blockchain_status(),
    })


@app.route("/api/score/onchain/<wallet>")
@_require_chain
def score_onchain(wallet):
    """Read credit score live from contract."""
    try:
        addr     = Web3.to_checksum_address(wallet)
        borrower = _lc.functions.getBorrower(addr).call()
        eligible, reason = _lc.functions.isEligible(addr).call()
        return ok({
            "wallet":      wallet,
            "credit_score":borrower[1],
            "active_loans":borrower[4],
            "default_count":borrower[6],
            "blacklisted": borrower[7],
            "eligible":    eligible,
            "reason":      reason,
        })
    except Exception as e:
        return err(str(e))


# ═══════════════════════════════════════════════════════════════
#  LOANS
# ═══════════════════════════════════════════════════════════════

@app.route("/api/loans/apply", methods=["POST"])
def loan_apply():
    """
    Validates eligibility. Returns call params for MetaMask.
    The user signs applyForLoan() directly from their browser wallet.
    """
    b      = request.get_json(silent=True) or {}
    wallet = b.get("wallet_address","").strip()
    amount = int(b.get("amount", 0))
    days   = int(b.get("duration_days", 90))
    purpose= b.get("purpose","General")

    if not wallet: return err("wallet_address required")
    if amount <= 0: return err("Invalid amount")

    # Check on-chain eligibility if connected
    if _w3 and _lc:
        try:
            eligible, reason = _lc.functions.isEligible(
                Web3.to_checksum_address(wallet)
            ).call()
            if not eligible:
                return err(f"Not eligible: {reason}", 403)
        except Exception as e:
            log.warning(f"Eligibility check failed: {e}")

    # Work out interest
    score = (_offchain["borrowers"].get(wallet) or {}).get("score", 500)
    rate  = _rate_pct(score)
    interest = int(amount * rate / 100)

    _log_tx("LOAN_APPLICATION", wallet, {"amount": amount})

    return ok({
        "status":          "PENDING_USER_SIGNATURE",
        "wallet":          wallet,
        "amount":          amount,
        "duration_days":   days,
        "purpose":         purpose,
        "interest_rate":   rate,
        "total_repayable": amount + interest,
        "contract":        _lc.address if _lc else None,
        "note":            "Call applyForLoan(amount_wei, days, purpose) via MetaMask",
        "blockchain":      _blockchain_status(),
    }, 201)


@app.route("/api/loans/approve", methods=["POST"])
@_require_chain
def loan_approve():
    """Admin approves on-chain — ETH disbursed atomically by contract."""
    b      = request.get_json(silent=True) or {}
    app_id = int(b.get("app_id", 0))
    if not app_id: return err("app_id required")

    try:
        app_data  = _lc.functions.getApp(app_id).call()
        amount    = app_data[2]   # principal in wei
        receipt   = _send_tx(
            _lc.functions.approveLoan(app_id),
            _dep["deployer"],
            value_wei=amount
        )
        _log_tx("LOAN_APPROVED", app_data[1], {"app_id": app_id, "tx": receipt["tx_hash"]})
        return ok({"app_id": app_id, "on_chain_tx": receipt["tx_hash"],
                   "block": receipt["block"], "blockchain": _blockchain_status()})
    except Exception as e:
        return err(f"Approval failed: {e}")


@app.route("/api/loans/reject", methods=["POST"])
@_require_chain
def loan_reject():
    b      = request.get_json(silent=True) or {}
    app_id = int(b.get("app_id", 0))
    reason = b.get("reason", "Admin decision")
    if not app_id: return err("app_id required")
    try:
        receipt = _send_tx(_lc.functions.rejectApp(app_id, reason), _dep["deployer"])
        return ok({"app_id": app_id, "on_chain_tx": receipt["tx_hash"],
                   "blockchain": _blockchain_status()})
    except Exception as e:
        return err(str(e))


@app.route("/api/loans/default", methods=["POST"])
@_require_chain
def loan_default():
    b       = request.get_json(silent=True) or {}
    loan_id = int(b.get("loan_id", 0))
    if not loan_id: return err("loan_id required")
    try:
        receipt = _send_tx(_lc.functions.markDefault(loan_id), _dep["deployer"])
        return ok({"loan_id": loan_id, "on_chain_tx": receipt["tx_hash"],
                   "blockchain": _blockchain_status()})
    except Exception as e:
        return err(str(e))


@app.route("/api/loans/<int:loan_id>")
@_require_chain
def loan_get(loan_id):
    try:
        raw = _lc.functions.getLoan(loan_id).call()
        STATUS = ["PENDING","ACTIVE","REPAID","DEFAULTED","REJECTED"]
        return ok({"loan": {
            "id":           raw[0],
            "borrower":     raw[1],
            "principal":    str(_w3.from_wei(raw[2], "ether")),
            "interest_bps": raw[3],
            "total_due":    str(_w3.from_wei(raw[4], "ether")),
            "amount_repaid":str(_w3.from_wei(raw[5], "ether")),
            "due_date":     raw[6],
            "status":       STATUS[raw[7]] if raw[7] < len(STATUS) else "UNKNOWN",
            "purpose":      raw[8],
        }, "source": "blockchain"})
    except Exception as e:
        return err(str(e))


@app.route("/api/borrowers/<wallet>/onchain")
@_require_chain
def borrower_onchain(wallet):
    try:
        addr     = Web3.to_checksum_address(wallet)
        b        = _lc.functions.getBorrower(addr).call()
        elig, r  = _lc.functions.isEligible(addr).call()
        kyc_raw  = _kyc.functions.identities(addr).call()
        return ok({
            "borrower": {
                "wallet":          b[0],
                "credit_score":    b[1],
                "total_borrowed":  str(_w3.from_wei(b[2], "ether")),
                "total_repaid":    str(_w3.from_wei(b[3], "ether")),
                "active_loans":    b[4],
                "completed_loans": b[5],
                "default_count":   b[6],
                "blacklisted":     b[7],
            },
            "eligibility": {"eligible": elig, "reason": r},
            "kyc": {
                "kyc_hash":     "0x" + kyc_raw[0].hex(),
                "is_verified":  kyc_raw[1],
                "level":        kyc_raw[2],
            },
        })
    except Exception as e:
        return err(str(e))


@app.route("/api/borrowers/<wallet>/loans")
@_require_chain
def borrower_loans(wallet):
    try:
        addr    = Web3.to_checksum_address(wallet)
        ids     = _lc.functions.getBorrowerLoans(addr).call()
        STATUS  = ["PENDING","ACTIVE","REPAID","DEFAULTED","REJECTED"]
        loans   = []
        for lid in ids:
            raw = _lc.functions.getLoan(lid).call()
            loans.append({
                "id": raw[0], "principal": str(_w3.from_wei(raw[2],"ether")),
                "status": STATUS[raw[7]] if raw[7]<len(STATUS) else "UNKNOWN",
                "purpose": raw[8],
            })
        return ok({"loans": loans, "count": len(loans)})
    except Exception as e:
        return err(str(e))


@app.route("/api/transactions")
def transactions():
    return ok({"transactions": _offchain["txlog"][:50]})


@app.route("/api/dashboard/stats")
def stats():
    s = {
        "total_borrowers": len(_offchain["borrowers"]),
        "total_transactions": len(_offchain["txlog"]),
    }
    if _w3 and _lc:
        try:
            s["chain_id"]        = _w3.eth.chain_id
            s["block_number"]    = _w3.eth.block_number
            s["contract_balance"]= str(_w3.from_wei(_w3.eth.get_balance(_lc.address), "ether"))
            s["loan_counter"]    = _lc.functions.loanCounter().call()
            s["app_counter"]     = _lc.functions.appCounter().call()
        except Exception:
            pass
    return ok(s)




# ═══════════════════════════════════════════════════════════════
#  ADMIN AUTH — wallet signature verification
# ═══════════════════════════════════════════════════════════════

def _verify_admin_signature(wallet, signature, timestamp):
    """
    Returns (True, "") or (False, error_message).
    Admin must sign: "lendchain-admin-{timestamp}" with deployer wallet.
    Timestamp must be within 5 minutes.
    """
    import time
    try:
        ts = int(timestamp)
        if abs(time.time() - ts) > 300:
            return False, "Timestamp expired — re-sign with current time"
    except (ValueError, TypeError):
        return False, "Invalid timestamp"

    if not _has_web3:
        return False, "Web3 not available"

    try:
        from eth_account.messages import encode_defunct
        msg       = encode_defunct(text=f"lendchain-admin-{timestamp}")
        recovered = _w3.eth.account.recover_message(msg, signature=signature)
    except Exception as e:
        return False, f"Signature error: {e}"

    deployer = ""
    if _dep:
        deployer = _dep.get("deployer", "")
    if not deployer:
        pk = os.getenv("DEPLOYER_PRIVATE_KEY", "")
        if pk and pk != "0x":
            try:
                deployer = _w3.eth.account.from_key(pk).address
            except Exception:
                pass

    if not deployer:
        return False, "Deployer address not found — check deployment.json or DEPLOYER_PRIVATE_KEY"

    if recovered.lower() != deployer.lower():
        log.warning(f"Admin auth FAILED | recovered={recovered} | expected={deployer}")
        return False, f"Unauthorized: {recovered[:10]}... is not the admin wallet"

    return True, ""


def require_admin(fn):
    """Decorator that enforces admin wallet signature on any route."""
    @wraps(fn)
    def wrapper(*args, **kwargs):
        wallet    = request.headers.get("X-Admin-Wallet", "").strip()
        signature = request.headers.get("X-Admin-Signature", "").strip()
        timestamp = request.headers.get("X-Admin-Timestamp", "").strip()

        if not all([wallet, signature, timestamp]):
            return err(
                "Admin auth required. Headers: X-Admin-Wallet, X-Admin-Signature, X-Admin-Timestamp",
                401
            )

        ok_flag, msg = _verify_admin_signature(wallet, signature, timestamp)
        if not ok_flag:
            return err(msg, 403)

        return fn(*args, **kwargs)
    return wrapper


@app.route("/api/admin/challenge", methods=["GET"])
def admin_challenge():
    """
    Returns a timestamp the admin must sign.
    Admin dashboard calls this first, then signs the challenge,
    then sends the signature with every admin request.
    """
    import time
    ts = int(time.time())
    deployer = (_dep or {}).get("deployer", "unknown")
    return ok({
        "timestamp":   ts,
        "message":     f"lendchain-admin-{ts}",
        "deployer":    deployer,
        "instruction": "Sign 'message' with deployer wallet, send as X-Admin-Signature header",
    })


@app.route("/api/admin/verify", methods=["POST"])
def admin_verify_auth():
    """Test endpoint — admin dashboard checks if their signature is valid."""
    b         = request.get_json(silent=True) or {}
    wallet    = b.get("wallet", "")
    signature = b.get("signature", "")
    timestamp = str(b.get("timestamp", ""))

    if not all([wallet, signature, timestamp]):
        return err("wallet, signature, timestamp required")

    ok_flag, msg = _verify_admin_signature(wallet, signature, timestamp)
    if not ok_flag:
        return err(msg, 403)

    deployer = (_dep or {}).get("deployer", "")
    return ok({
        "authenticated": True,
        "wallet":        wallet,
        "deployer":      deployer,
        "role":          "ADMIN",
    })


# ── Protect existing admin endpoints with signature auth ──────

@app.route("/api/admin/kyc/verify/<wallet>", methods=["POST"])
@require_admin
@_require_chain
def admin_kyc_verify(wallet):
    """Admin verifies KYC on-chain. Requires wallet signature."""
    b     = request.get_json(silent=True) or {}
    level = int(b.get("level", 2))
    addr  = Web3.to_checksum_address(wallet)
    try:
        receipt = _send_tx(_kyc.functions.verifyIdentity(addr, level), _dep["deployer"])
    except Exception as e:
        return err(f"On-chain TX failed: {e}")
    if wallet in _offchain["borrowers"]:
        _offchain["borrowers"][wallet]["status"] = "VERIFIED"
    _log_tx("KYC_VERIFIED", wallet, {"tx": receipt["tx_hash"]})
    return ok({"wallet": wallet, "status": "VERIFIED", "level": level,
               "on_chain_tx": receipt["tx_hash"], "block": receipt["block"]})


@app.route("/api/admin/loans/approve", methods=["POST"])
@require_admin
@_require_chain
def admin_loan_approve():
    """Admin approves loan on-chain. Requires wallet signature."""
    b      = request.get_json(silent=True) or {}
    app_id = int(b.get("app_id", 0))
    if not app_id:
        return err("app_id required")
    try:
        app_data = _lc.functions.getApp(app_id).call()
        amount   = app_data[2]
        receipt  = _send_tx(_lc.functions.approveLoan(app_id), _dep["deployer"], value_wei=amount)
        _log_tx("LOAN_APPROVED", app_data[1], {"app_id": app_id, "tx": receipt["tx_hash"]})
        return ok({"app_id": app_id, "on_chain_tx": receipt["tx_hash"], "block": receipt["block"]})
    except Exception as e:
        return err(f"Approval failed: {e}")


@app.route("/api/admin/loans/reject", methods=["POST"])
@require_admin
@_require_chain
def admin_loan_reject():
    """Admin rejects loan. Requires wallet signature."""
    b      = request.get_json(silent=True) or {}
    app_id = int(b.get("app_id", 0))
    reason = b.get("reason", "Admin decision")
    if not app_id:
        return err("app_id required")
    try:
        receipt = _send_tx(_lc.functions.rejectApp(app_id, reason), _dep["deployer"])
        return ok({"app_id": app_id, "on_chain_tx": receipt["tx_hash"]})
    except Exception as e:
        return err(str(e))


@app.route("/api/admin/loans/default", methods=["POST"])
@require_admin
@_require_chain
def admin_loan_default():
    """Admin marks loan defaulted. Requires wallet signature."""
    b       = request.get_json(silent=True) or {}
    loan_id = int(b.get("loan_id", 0))
    if not loan_id:
        return err("loan_id required")
    try:
        receipt = _send_tx(_lc.functions.markDefault(loan_id), _dep["deployer"])
        return ok({"loan_id": loan_id, "on_chain_tx": receipt["tx_hash"]})
    except Exception as e:
        return err(str(e))


@app.route("/api/admin/borrowers")
@require_admin
def admin_borrowers():
    """Admin-only: list all borrowers with full details."""
    return ok({"borrowers": list(_offchain["borrowers"].values()),
               "count": len(_offchain["borrowers"])})

# ═══════════════════════════════════════════════════════════════
if __name__ == "__main__":
    _init_web3()
    bc = _blockchain_status()
    print("\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    print("  🔐 LendChain — Real Blockchain API v3")
    print(f"  Blockchain : {'✅ CONNECTED' if bc['connected'] else '❌ OFFLINE'}")
    if bc["connected"]:
        print(f"  Chain ID   : {bc['chain_id']}")
        print(f"  Block      : {bc['block']}")
    else:
        print("  Run:  cd contracts && npx hardhat node")
        print("        npm run deploy:local")
    print("  API        : http://localhost:5000")
    print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n")
    app.run(debug=True, host="0.0.0.0", port=5000)