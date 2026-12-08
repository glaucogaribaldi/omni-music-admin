// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/**
 * @title ZavMandateSoulboundERC5192
 * @notice Minimal ERC-721 + ERC-5192 Soulbound attestation contract for OMA/ZAV confirmed mandates.
 * @dev
 *   - Strictly non-transferable (ERC-5192 locked(tokenId) == true permanently).
 *   - Stores ZERO private metadata on-chain: only opaque commitmentHash (salted SHA-256)
 *     and opaque issuanceIdHash (prevents duplicate mints across crash/restart retries).
 *   - Token possession does NOT transfer music/publishing rights or grant access to OMA masters
 *     or contracts; formal bilateral acceptance inside OMA is always required.
 *   - Intended ONLY for local EVM testnets or public EVM testnets (e.g. Sepolia 11155111).
 */
interface IERC165 {
    function supportsInterface(bytes4 interfaceId) external view returns (bool);
}

interface IERC5192 {
    event Locked(uint256 tokenId);
    event Unlocked(uint256 tokenId);
    function locked(uint256 tokenId) external view returns (bool);
}

contract ZavMandateSoulboundERC5192 is IERC165, IERC5192 {
    string public constant name = "OMA ZAV Mandate Attestation";
    string public constant symbol = "OMAZAV";

    address public immutable technicalIssuer;
    uint256 private _tokenCount;

    mapping(uint256 => address) private _owners;
    mapping(uint256 => bytes32) private _commitments;
    mapping(bytes32 => uint256) private _issuanceToToken;

    event Transfer(address indexed from, address indexed to, uint256 indexed tokenId);
    event MandateAttested(
        uint256 indexed tokenId,
        address indexed recipientWallet,
        bytes32 commitmentHash,
        bytes32 issuanceIdHash
    );

    error OnlyTechnicalIssuer();
    error ZeroAddress();
    error IssuanceAlreadyMinted(uint256 existingTokenId);
    error NonexistentToken(uint256 tokenId);
    error SoulboundTransferLocked(uint256 tokenId);

    constructor(address _technicalIssuer) {
        if (_technicalIssuer == address(0)) revert ZeroAddress();
        technicalIssuer = _technicalIssuer;
    }

    function supportsInterface(bytes4 interfaceId) external pure override returns (bool) {
        return
            interfaceId == 0x01ffc9a7 || // ERC-165
            interfaceId == 0x80ac58cd || // ERC-721
            interfaceId == 0xb45a3c0e;   // ERC-5192
    }

    function totalSupply() external view returns (uint256) {
        return _tokenCount;
    }

    function ownerOf(uint256 tokenId) external view returns (address) {
        address owner = _owners[tokenId];
        if (owner == address(0)) revert NonexistentToken(tokenId);
        return owner;
    }

    function locked(uint256 tokenId) external view override returns (bool) {
        if (_owners[tokenId] == address(0)) revert NonexistentToken(tokenId);
        return true;
    }

    function getCommitment(uint256 tokenId) external view returns (bytes32) {
        if (_owners[tokenId] == address(0)) revert NonexistentToken(tokenId);
        return _commitments[tokenId];
    }

    function tokenByIssuanceId(bytes32 issuanceIdHash) external view returns (uint256) {
        return _issuanceToToken[issuanceIdHash];
    }

    function mintLockedToken(
        address to,
        bytes32 commitmentHash,
        bytes32 issuanceIdHash
    ) external returns (uint256 tokenId) {
        if (msg.sender != technicalIssuer) revert OnlyTechnicalIssuer();
        if (to == address(0)) revert ZeroAddress();
        uint256 existing = _issuanceToToken[issuanceIdHash];
        if (existing != 0) revert IssuanceAlreadyMinted(existing);

        unchecked {
            tokenId = ++_tokenCount;
        }
        _owners[tokenId] = to;
        _commitments[tokenId] = commitmentHash;
        _issuanceToToken[issuanceIdHash] = tokenId;

        emit Transfer(address(0), to, tokenId);
        emit Locked(tokenId);
        emit MandateAttested(tokenId, to, commitmentHash, issuanceIdHash);
    }

    function transferFrom(address, address, uint256 tokenId) external view {
        if (_owners[tokenId] == address(0)) revert NonexistentToken(tokenId);
        revert SoulboundTransferLocked(tokenId);
    }
}
