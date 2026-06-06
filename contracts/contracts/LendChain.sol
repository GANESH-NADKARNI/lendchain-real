// SPDX-License-Identifier: MIT
pragma solidity ^0.8.19;

import "./KYCRegistry.sol";

/// @title LendChain - Core Lending Smart Contract
/// @notice Manages credit scoring, loan lifecycle, and repayment on Ethereum

contract LendChain {

    // ─── ENUMS ─────────────────────────────────────────
    enum LoanStatus { PENDING, APPROVED, REJECTED, ACTIVE, REPAID, DEFAULTED, CANCELLED }

    // ─── STRUCTS ───────────────────────────────────────
    struct Borrower {
        address wallet;
        uint256 creditScore;       // 0-1000 from ML oracle
        uint256 totalBorrowed;
        uint256 totalRepaid;
        uint256 activeLoans;
        uint256 completedLoans;
        uint256 defaultCount;
        uint256 lastScoreUpdate;
        bool    blacklisted;
    }

    struct Loan {
        uint256 id;
        address borrower;
        uint256 principal;          // in wei
        uint256 interestRate;       // basis points (500 = 5%)
        uint256 totalRepayable;     // principal + interest
        uint256 amountRepaid;
        uint256 disbursedAt;
        uint256 dueDate;
        LoanStatus status;
        string  purpose;
        bytes32 applicationHash;    // hash of off-chain application data
    }

    struct LoanApplication {
        uint256 id;
        address applicant;
        uint256 requestedAmount;
        uint256 durationDays;
        string  purpose;
        uint256 appliedAt;
        bool    processed;
    }

    // ─── STATE ─────────────────────────────────────────
    address public owner;
    address public mlOracle;
    KYCRegistry public kycRegistry;

    uint256 public loanCounter;
    uint256 public appCounter;
    uint256 public totalValueLocked;
    uint256 public minCreditScore  = 500;
    uint256 public maxLoanAmount   = 10 ether;
    uint256 public minLoanAmount   = 0.01 ether;

    mapping(address => Borrower)         public borrowers;
    mapping(uint256 => Loan)             public loans;
    mapping(uint256 => LoanApplication)  public applications;
    mapping(address => uint256[])        public borrowerLoans;
    mapping(address => uint256[])        public borrowerApplications;

    // ─── EVENTS ────────────────────────────────────────
    event BorrowerInitialized(address indexed wallet);
    event CreditScoreSet(address indexed borrower, uint256 score, address oracle);
    event LoanApplicationSubmitted(uint256 indexed appId, address indexed applicant, uint256 amount);
    event LoanCreated(uint256 indexed loanId, address indexed borrower, uint256 amount, uint256 rate);
    event LoanApproved(uint256 indexed loanId, uint256 disbursedAmount);
    event LoanRejected(uint256 indexed loanId, string reason);
    event LoanRepayment(uint256 indexed loanId, address borrower, uint256 amount, uint256 remaining);
    event LoanFullyRepaid(uint256 indexed loanId, address borrower);
    event LoanDefaulted(uint256 indexed loanId, address borrower);
    event BorrowerBlacklisted(address indexed borrower, string reason);
    event FundsDeposited(address indexed from, uint256 amount);
    event FundsWithdrawn(address indexed to, uint256 amount);

    // ─── MODIFIERS ─────────────────────────────────────
    modifier onlyOwner()  { require(msg.sender == owner,     "Caller is not owner"); _; }
    modifier onlyOracle() { require(msg.sender == mlOracle,  "Caller is not oracle"); _; }

    modifier notBlacklisted() {
        require(!borrowers[msg.sender].blacklisted, "Account is blacklisted");
        _;
    }

    modifier kycVerified() {
        require(kycRegistry.isVerified(msg.sender), "KYC verification required");
        _;
    }

    modifier loanExists(uint256 _id) {
        require(_id > 0 && _id <= loanCounter, "Loan does not exist");
        _;
    }

    // ─── CONSTRUCTOR ───────────────────────────────────
    constructor(address _mlOracle, address _kycRegistry) {
        owner       = msg.sender;
        mlOracle    = _mlOracle;
        kycRegistry = KYCRegistry(_kycRegistry);
    }

    // ─── BORROWER FUNCTIONS ────────────────────────────

    /// @notice Initialize borrower profile (auto-called on first interaction)
    function initBorrower() external kycVerified notBlacklisted {
        require(borrowers[msg.sender].wallet == address(0), "Already initialized");
        borrowers[msg.sender].wallet = msg.sender;
        emit BorrowerInitialized(msg.sender);
    }

    /// @notice Submit a loan application
    function applyForLoan(
        uint256 _amount,
        uint256 _durationDays,
        string  calldata _purpose
    ) external kycVerified notBlacklisted returns (uint256) {

        if (borrowers[msg.sender].wallet == address(0)) {
            borrowers[msg.sender].wallet = msg.sender;
        }

        require(_amount >= minLoanAmount && _amount <= maxLoanAmount, "Amount out of bounds");
        require(_durationDays >= 7 && _durationDays <= 365, "Duration must be 7-365 days");
        require(borrowers[msg.sender].creditScore >= minCreditScore, "Credit score below minimum");
        require(borrowers[msg.sender].activeLoans < 2, "Max 2 concurrent active loans");

        appCounter++;
        applications[appCounter] = LoanApplication({
            id:              appCounter,
            applicant:       msg.sender,
            requestedAmount: _amount,
            durationDays:    _durationDays,
            purpose:         _purpose,
            appliedAt:       block.timestamp,
            processed:       false
        });

        borrowerApplications[msg.sender].push(appCounter);
        emit LoanApplicationSubmitted(appCounter, msg.sender, _amount);
        return appCounter;
    }

    /// @notice Cancel a pending application
    function cancelApplication(uint256 _appId) external {
        require(applications[_appId].applicant == msg.sender, "Not your application");
        require(!applications[_appId].processed, "Already processed");
        applications[_appId].processed = true;
    }

    /// @notice Make a repayment on an active loan
    function repayLoan(uint256 _loanId) external payable loanExists(_loanId) {
        Loan storage loan = loans[_loanId];
        require(loan.borrower  == msg.sender, "Not your loan");
        require(loan.status    == LoanStatus.ACTIVE, "Loan not active");
        require(msg.value > 0, "Payment must be > 0");

        uint256 remaining = loan.totalRepayable - loan.amountRepaid;
        require(msg.value <= remaining, "Overpayment - send exact remaining amount");

        loan.amountRepaid += msg.value;
        borrowers[msg.sender].totalRepaid += msg.value;

        uint256 newRemaining = loan.totalRepayable - loan.amountRepaid;
        emit LoanRepayment(_loanId, msg.sender, msg.value, newRemaining);

        if (loan.amountRepaid >= loan.totalRepayable) {
            loan.status = LoanStatus.REPAID;
            borrowers[msg.sender].activeLoans--;
            borrowers[msg.sender].completedLoans++;

            // Reward on-time repayment with credit score boost
            if (block.timestamp <= loan.dueDate) {
                _adjustScore(msg.sender, true, 25);
            } else {
                _adjustScore(msg.sender, true, 10); // late but paid
            }

            emit LoanFullyRepaid(_loanId, msg.sender);
        }
    }

    // ─── OWNER FUNCTIONS ───────────────────────────────

    /// @notice Approve an application and create+disburse a loan
    function approveLoan(uint256 _appId) external payable onlyOwner {
        LoanApplication storage app = applications[_appId];
        require(!app.processed,  "Application already processed");
        require(msg.value >= app.requestedAmount, "Insufficient disbursement funds");

        app.processed = true;
        uint256 rate  = _getInterestRate(borrowers[app.applicant].creditScore);

        loanCounter++;
        uint256 interest    = app.requestedAmount * rate / 10000;
        uint256 totalRepay  = app.requestedAmount + interest;
        bytes32 appHash     = keccak256(abi.encodePacked(app.applicant, app.requestedAmount, block.timestamp));

        loans[loanCounter] = Loan({
            id:              loanCounter,
            borrower:        app.applicant,
            principal:       app.requestedAmount,
            interestRate:    rate,
            totalRepayable:  totalRepay,
            amountRepaid:    0,
            disbursedAt:     block.timestamp,
            dueDate:         block.timestamp + (app.durationDays * 1 days),
            status:          LoanStatus.ACTIVE,
            purpose:         app.purpose,
            applicationHash: appHash
        });

        borrowers[app.applicant].activeLoans++;
        borrowers[app.applicant].totalBorrowed += app.requestedAmount;
        borrowerLoans[app.applicant].push(loanCounter);
        totalValueLocked += app.requestedAmount;

        // Disburse funds
        payable(app.applicant).transfer(app.requestedAmount);

        // Return excess funds if overpaid
        if (msg.value > app.requestedAmount) {
            payable(msg.sender).transfer(msg.value - app.requestedAmount);
        }

        emit LoanCreated(loanCounter, app.applicant, app.requestedAmount, rate);
        emit LoanApproved(loanCounter, app.requestedAmount);
    }

    /// @notice Reject a loan application
    function rejectLoan(uint256 _appId, string calldata _reason) external onlyOwner {
        require(!applications[_appId].processed, "Already processed");
        applications[_appId].processed = true;
        emit LoanRejected(_appId, _reason);
    }

    /// @notice Mark an overdue loan as defaulted
    function markDefault(uint256 _loanId) external onlyOwner loanExists(_loanId) {
        Loan storage loan = loans[_loanId];
        require(loan.status    == LoanStatus.ACTIVE, "Not active");
        require(block.timestamp > loan.dueDate, "Not yet overdue");

        loan.status = LoanStatus.DEFAULTED;
        borrowers[loan.borrower].activeLoans--;
        borrowers[loan.borrower].defaultCount++;
        totalValueLocked -= (loan.principal - loan.amountRepaid);

        _adjustScore(loan.borrower, false, 150);

        // Blacklist after 2+ defaults
        if (borrowers[loan.borrower].defaultCount >= 2) {
            borrowers[loan.borrower].blacklisted = true;
            emit BorrowerBlacklisted(loan.borrower, "Multiple loan defaults");
        }

        emit LoanDefaulted(_loanId, loan.borrower);
    }

    /// @notice Blacklist a borrower (fraud detected)
    function blacklistBorrower(address _borrower, string calldata _reason) external onlyOwner {
        borrowers[_borrower].blacklisted = true;
        emit BorrowerBlacklisted(_borrower, _reason);
    }

    function setMinCreditScore(uint256 _score) external onlyOwner { minCreditScore = _score; }
    function setMaxLoanAmount(uint256 _amount) external onlyOwner  { maxLoanAmount  = _amount; }
    function setMLOracle(address _oracle) external onlyOwner       { mlOracle = _oracle; }

    function withdrawFunds(uint256 _amount) external onlyOwner {
        require(address(this).balance >= _amount, "Insufficient balance");
        payable(owner).transfer(_amount);
        emit FundsWithdrawn(owner, _amount);
    }

    // ─── ORACLE FUNCTIONS ──────────────────────────────

    /// @notice ML oracle sets a borrower's credit score
    function setCreditScore(address _borrower, uint256 _score) external onlyOracle {
        require(_score <= 1000, "Score out of range");

        if (borrowers[_borrower].wallet == address(0)) {
            borrowers[_borrower].wallet = _borrower;
        }

        borrowers[_borrower].creditScore    = _score;
        borrowers[_borrower].lastScoreUpdate = block.timestamp;
        emit CreditScoreSet(_borrower, _score, msg.sender);
    }

    // ─── INTERNAL ──────────────────────────────────────

    function _adjustScore(address _borrower, bool _increase, uint256 _delta) internal {
        uint256 current = borrowers[_borrower].creditScore;
        if (_increase) {
            borrowers[_borrower].creditScore = current + _delta > 1000 ? 1000 : current + _delta;
        } else {
            borrowers[_borrower].creditScore = current > _delta ? current - _delta : 0;
        }
    }

    function _getInterestRate(uint256 _score) internal pure returns (uint256) {
        if (_score >= 900) return 300;
        if (_score >= 800) return 500;
        if (_score >= 700) return 800;
        if (_score >= 600) return 1200;
        return 1800;
    }

    // ─── VIEW FUNCTIONS ────────────────────────────────

    function getLoan(uint256 _id) external view returns (Loan memory) {
        return loans[_id];
    }

    function getBorrower(address _wallet) external view returns (Borrower memory) {
        return borrowers[_wallet];
    }

    function getBorrowerLoanIds(address _wallet) external view returns (uint256[] memory) {
        return borrowerLoans[_wallet];
    }

    function getApplication(uint256 _id) external view returns (LoanApplication memory) {
        return applications[_id];
    }

    function getInterestRate(uint256 _score) external pure returns (uint256) {
        return _getInterestRate(_score);
    }

    function getContractBalance() external view returns (uint256) {
        return address(this).balance;
    }

    function isEligible(address _borrower) external view returns (bool, string memory) {
        if (borrowers[_borrower].blacklisted)            return (false, "Blacklisted");
        if (!kycRegistry.isVerified(_borrower))          return (false, "KYC not verified");
        if (borrowers[_borrower].creditScore < minCreditScore) return (false, "Credit score too low");
        if (borrowers[_borrower].activeLoans >= 2)       return (false, "Too many active loans");
        return (true, "Eligible");
    }

    receive() external payable {
        emit FundsDeposited(msg.sender, msg.value);
    }
}
