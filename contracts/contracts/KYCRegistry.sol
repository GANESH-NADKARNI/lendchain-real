// SPDX-License-Identifier: MIT
pragma solidity ^0.8.19;

/// @title KYCRegistry - On-chain identity verification registry
/// @notice Stores KYC document hashes and verification status
/// @dev Separates identity management from lending logic

contract KYCRegistry {

    // ─── STRUCTS ───────────────────────────────────────
    struct Identity {
        bytes32 kycHash;          // SHA-256 of KYC documents
        bool    isVerified;
        uint8   verificationLevel; // 0=none, 1=basic, 2=full, 3=premium
        uint256 verifiedAt;
        uint256 expiresAt;         // KYC expiry (1 year by default)
        address verifiedBy;        // Admin who verified
    }

    // ─── STATE ─────────────────────────────────────────
    address public owner;
    mapping(address => Identity)   public identities;
    mapping(bytes32 => bool)       public usedHashes;   // prevent duplicate KYC
    mapping(address => bool)       public admins;
    address[] public registeredUsers;

    uint256 public constant KYC_VALIDITY = 365 days;

    // ─── EVENTS ────────────────────────────────────────
    event IdentityRegistered(address indexed user, bytes32 kycHash, uint256 timestamp);
    event IdentityVerified(address indexed user, uint8 level, address admin);
    event IdentityRevoked(address indexed user, string reason);
    event AdminAdded(address indexed admin);
    event AdminRemoved(address indexed admin);

    // ─── MODIFIERS ─────────────────────────────────────
    modifier onlyOwner() { require(msg.sender == owner, "Not owner"); _; }
    modifier onlyAdmin() { require(admins[msg.sender] || msg.sender == owner, "Not admin"); _; }

    constructor() {
        owner = msg.sender;
        admins[msg.sender] = true;
    }

    // ─── REGISTRATION ──────────────────────────────────

    /// @notice User registers their KYC hash (documents hashed off-chain)
    function registerIdentity(bytes32 _kycHash) external {
        require(identities[msg.sender].kycHash == bytes32(0), "Already registered");
        require(!usedHashes[_kycHash], "KYC hash already used - possible duplicate identity");

        identities[msg.sender] = Identity({
            kycHash:           _kycHash,
            isVerified:        false,
            verificationLevel: 0,
            verifiedAt:        0,
            expiresAt:         0,
            verifiedBy:        address(0)
        });

        usedHashes[_kycHash] = true;
        registeredUsers.push(msg.sender);

        emit IdentityRegistered(msg.sender, _kycHash, block.timestamp);
    }

    /// @notice Update KYC hash (e.g. documents renewed)
    function updateKYCHash(bytes32 _newHash) external {
        require(identities[msg.sender].kycHash != bytes32(0), "Not registered");
        require(!usedHashes[_newHash], "Hash already used");

        usedHashes[identities[msg.sender].kycHash] = false; // release old hash
        identities[msg.sender].kycHash = _newHash;
        identities[msg.sender].isVerified = false; // requires re-verification
        usedHashes[_newHash] = true;
    }

    // ─── ADMIN FUNCTIONS ───────────────────────────────

    /// @notice Admin verifies a user's identity
    function verifyIdentity(address _user, uint8 _level) external onlyAdmin {
        require(identities[_user].kycHash != bytes32(0), "User not registered");
        require(_level >= 1 && _level <= 3, "Invalid level");

        identities[_user].isVerified        = true;
        identities[_user].verificationLevel = _level;
        identities[_user].verifiedAt        = block.timestamp;
        identities[_user].expiresAt         = block.timestamp + KYC_VALIDITY;
        identities[_user].verifiedBy        = msg.sender;

        emit IdentityVerified(_user, _level, msg.sender);
    }

    /// @notice Revoke a user's verified status (e.g. fraud detected)
    function revokeIdentity(address _user, string calldata _reason) external onlyAdmin {
        require(identities[_user].isVerified, "Not verified");
        identities[_user].isVerified        = false;
        identities[_user].verificationLevel = 0;
        emit IdentityRevoked(_user, _reason);
    }

    function addAdmin(address _admin) external onlyOwner {
        admins[_admin] = true;
        emit AdminAdded(_admin);
    }

    function removeAdmin(address _admin) external onlyOwner {
        admins[_admin] = false;
        emit AdminRemoved(_admin);
    }

    // ─── VIEW FUNCTIONS ────────────────────────────────

    function isVerified(address _user) external view returns (bool) {
        Identity memory id = identities[_user];
        return id.isVerified && block.timestamp < id.expiresAt;
    }

    function getVerificationLevel(address _user) external view returns (uint8) {
        return identities[_user].verificationLevel;
    }

    function getRegisteredCount() external view returns (uint256) {
        return registeredUsers.length;
    }

    function isKYCExpired(address _user) external view returns (bool) {
        return block.timestamp >= identities[_user].expiresAt;
    }
}
