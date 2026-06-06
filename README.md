# 🔐 LendChain — Real Blockchain Edition

All KYC hashes, credit scores, loan applications, approvals, and repayments
are **real Ethereum transactions** — not simulations.

---

## What Is Actually On-Chain

| Action | Contract Call | Signer |
|--------|--------------|--------|
| Register KYC | `KYCRegistry.registerIdentity(bytes32)` | User (MetaMask) |
| Verify KYC | `KYCRegistry.verifyIdentity(address, level)` | Admin wallet (backend) |
| Set credit score | `LendChain.setCreditScore(address, score)` | Oracle wallet (backend) |
| Apply for loan | `LendChain.applyForLoan(amount, days, purpose)` | User (MetaMask) |
| Approve + disburse ETH | `LendChain.approveLoan(appId)` | Admin wallet (backend) |
| Repay loan | `LendChain.repayLoan(loanId)` payable | User (MetaMask) |
| Mark default | `LendChain.markDefault(loanId)` | Admin wallet (backend) |

---

## Quick Start

### Step 1 — Start Local Hardhat Node
```bash
cd contracts
npm install
npx hardhat node
# Keep this terminal running — it gives you 20 test accounts each with 10,000 ETH
```

### Step 2 — Deploy Contracts
```bash
# In a new terminal:
cd contracts
npx hardhat run scripts/deploy.js --network localhost
# ✅ Writes ABIs + addresses to:
#   frontend/src/contracts/deployment.json
#   frontend/src/contracts/KYCRegistry.abi.json
#   frontend/src/contracts/LendChain.abi.json
#   backend/contracts/ (same files)
```

### Step 3 — Start Backend
```bash
cd backend
pip install -r requirements.txt
python app.py
# ✅ API at http://localhost:5000
# ✅ Connected to Hardhat node
```

### Step 4 — Open Frontend
```bash
# Serve with any static server (required for fetch() to work):
cd frontend
npx serve .       # or: python -m http.server 3000
# Open http://localhost:3000
```

### Step 5 — Connect MetaMask to Hardhat
1. Open MetaMask → Networks → Add Network
2. Network Name: `Hardhat`
3. RPC URL: `http://127.0.0.1:8545`
4. Chain ID: `31337`
5. Import a test account: copy any private key from the `npx hardhat node` output

---

## Deploy to Sepolia Testnet

```bash
# Create .env in contracts/:
SEPOLIA_RPC_URL=https://sepolia.infura.io/v3/YOUR_KEY
DEPLOYER_PRIVATE_KEY=0xyour_private_key

# Get test ETH: https://sepoliafaucet.com

cd contracts
npx hardhat run scripts/deploy.js --network sepolia
```

Then update `frontend/index.html`:
```js
const EXPLORER = "https://sepolia.etherscan.io/tx/";
```

---

## Architecture

```
Browser (MetaMask)                    Hardhat / Ethereum
      │                                       │
      │  registerIdentity()  ─────────────►  KYCRegistry.sol
      │  applyForLoan()      ─────────────►  LendChain.sol
      │  repayLoan() + ETH   ─────────────►  LendChain.sol
      │
      │  REST API calls
      ▼
Flask Backend (Python)
      │
      │  verifyIdentity()    ─────────────►  KYCRegistry.sol  (admin key)
      │  setCreditScore()    ─────────────►  LendChain.sol    (oracle key)
      │  approveLoan()       ─────────────►  LendChain.sol    (admin key)
      │
      ▼
ML Model (Gradient Boosting)
  → computes 0–1000 credit score
  → oracle signs + pushes on-chain
```

---

## Contracts

| Contract | Role |
|----------|------|
| `KYCRegistry.sol` | SHA-256 identity registry, duplicate prevention, 1yr expiry |
| `LendChain.sol` | Loan lifecycle, credit score gating, auto ETH disbursement |

Both contracts are verified Solidity 0.8.19.
