-- Schema di integrazione ZAV Completo (Fasi 2–8):
-- Modello Musicale, Snapshot Pacchetti, Accordi (7 Forme), Concessioni Territoriali,
-- Cronologia Eventi a Doppia Data, Stanze di Contestazione Neutrali, Rettifiche Ledger e Attestazioni NFT ERC-5192.

-- 1. Snapshot e Versioni Attese per Revisioni Immutabili
CREATE TABLE IF NOT EXISTS package_snapshots (
    package_id TEXT NOT NULL,
    cliente_id TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK(revision >= 1),
    previous_revision INTEGER CHECK(previous_revision IS NULL OR previous_revision < revision),
    profile TEXT NOT NULL,
    manifest_sha256 TEXT NOT NULL,
    package_sha256 TEXT,
    key_identifier TEXT,
    state TEXT NOT NULL CHECK(state IN ('draft', 'validated', 'released', 'revoked')),
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    revoked_at TEXT,
    revocation_reason TEXT,
    PRIMARY KEY(package_id, revision),
    FOREIGN KEY(cliente_id) REFERENCES clients(cliente_id)
);
CREATE INDEX IF NOT EXISTS idx_pkg_client ON package_snapshots(cliente_id, state);

-- 1b. Metadati e Artefatti Fisici dei Pacchetti ZAV Emessi (.zav / .zavlight / .zavdelta)
CREATE TABLE IF NOT EXISTS zav_package_artifacts (
    package_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    cliente_id TEXT NOT NULL,
    package_type TEXT NOT NULL CHECK(package_type IN ('full', 'light', 'delta')),
    recipient TEXT NOT NULL,
    release_ids_json TEXT NOT NULL DEFAULT '[]',
    work_ids_json TEXT NOT NULL DEFAULT '[]',
    public_manifest_json TEXT NOT NULL,
    receipts_json TEXT NOT NULL DEFAULT '[]',
    file_path TEXT NOT NULL,
    byte_size INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY(package_id, revision),
    FOREIGN KEY(package_id, revision) REFERENCES package_snapshots(package_id, revision),
    FOREIGN KEY(cliente_id) REFERENCES clients(cliente_id)
);
CREATE INDEX IF NOT EXISTS idx_zav_art_client ON zav_package_artifacts(cliente_id, created_at);

-- 2. Accordi e Versioni Immutabili (7 tipologie di accordo previste in agreement-forms.en.json)
CREATE TABLE IF NOT EXISTS agreements (
    agreement_id TEXT NOT NULL,
    cliente_id TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
    agreement_type TEXT NOT NULL,
    initiator_id TEXT NOT NULL,
    partner_id TEXT NOT NULL,
    document_sha256 TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'proposed' CHECK(status IN ('proposed', 'accepted', 'rejected', 'disputed', 'expired', 'revoked')),
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    effective_from TEXT NOT NULL,
    effective_to TEXT CHECK(effective_to IS NULL OR effective_to >= effective_from),
    terms_json TEXT,
    PRIMARY KEY(agreement_id, version),
    FOREIGN KEY(cliente_id) REFERENCES clients(cliente_id),
    FOREIGN KEY(cliente_id, initiator_id) REFERENCES subjects(cliente_id, soggetto_id),
    FOREIGN KEY(cliente_id, partner_id) REFERENCES subjects(cliente_id, soggetto_id)
);
CREATE INDEX IF NOT EXISTS idx_agr_partner ON agreements(cliente_id, partner_id, status);

-- 3. Righe di Concessione Diritti e Territori (Mandati e Licenze per Opera o Registrazione)
-- Stati di diritto previsti: missing, declared, confirmed, disputed, expired
CREATE TABLE IF NOT EXISTS right_grants (
    grant_id TEXT PRIMARY KEY NOT NULL,
    cliente_id TEXT NOT NULL,
    agreement_id TEXT NOT NULL,
    agreement_version INTEGER NOT NULL DEFAULT 1,
    object_type TEXT NOT NULL CHECK(object_type IN ('work', 'recording')),
    object_id TEXT NOT NULL,
    right_type TEXT NOT NULL CHECK(right_type IN ('publishing_admin', 'master_license', 'synchronization', 'neighboring_rights', 'mechanical')),
    grantor_id TEXT NOT NULL,
    grantee_id TEXT NOT NULL,
    exclusive INTEGER NOT NULL DEFAULT 0 CHECK(exclusive IN (0, 1)),
    territory_scope TEXT NOT NULL DEFAULT 'WORLDWIDE',
    territories_included TEXT NOT NULL,
    territories_excluded TEXT DEFAULT '',
    share_percent NUMERIC NOT NULL DEFAULT 100.00 CHECK(share_percent >= 0 AND share_percent <= 100.00),
    right_status TEXT NOT NULL DEFAULT 'declared' CHECK(right_status IN ('missing', 'declared', 'confirmed', 'disputed', 'expired')),
    valid_from TEXT NOT NULL,
    valid_to TEXT CHECK(valid_to IS NULL OR valid_to >= valid_from),
    post_term_collection_months INTEGER DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY(agreement_id, agreement_version) REFERENCES agreements(agreement_id, version),
    FOREIGN KEY(cliente_id) REFERENCES clients(cliente_id),
    FOREIGN KEY(cliente_id, grantor_id) REFERENCES subjects(cliente_id, soggetto_id),
    FOREIGN KEY(cliente_id, grantee_id) REFERENCES subjects(cliente_id, soggetto_id)
);
CREATE INDEX IF NOT EXISTS idx_grant_obj ON right_grants(cliente_id, object_type, object_id, right_type, right_status);
CREATE INDEX IF NOT EXISTS idx_grant_period ON right_grants(valid_from, valid_to);

-- 4. Ledger Eventi con Cronologia a Doppia Data (tempo di registrazione ed efficacia formale)
CREATE TABLE IF NOT EXISTS right_ledger_events (
    event_id TEXT PRIMARY KEY NOT NULL,
    cliente_id TEXT NOT NULL,
    object_type TEXT NOT NULL CHECK(object_type IN ('work', 'recording', 'agreement', 'grant')),
    object_id TEXT NOT NULL,
    event_type TEXT NOT NULL CHECK(event_type IN ('proposed', 'accepted', 'rejected', 'disputed', 'amended', 'revoked', 'expired')),
    expected_version INTEGER NOT NULL DEFAULT 1,
    registered_at TEXT NOT NULL DEFAULT (datetime('now')),
    effective_at TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    correlation_id TEXT,
    proof_sha256 TEXT,
    payload_json TEXT NOT NULL,
    FOREIGN KEY(cliente_id) REFERENCES clients(cliente_id)
);
CREATE INDEX IF NOT EXISTS idx_evt_timeline ON right_ledger_events(cliente_id, object_id, effective_at);
CREATE INDEX IF NOT EXISTS idx_evt_reg ON right_ledger_events(registered_at);

-- 5. Stanze di Contestazione Neutrali (Fase 6)
CREATE TABLE IF NOT EXISTS zav_reachability_consents (
    user_id TEXT PRIMARY KEY NOT NULL,
    consent_version TEXT NOT NULL,
    consented_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS zav_dispute_cases (
    case_id TEXT PRIMARY KEY NOT NULL,
    cliente_id TEXT NOT NULL,
    initiator_id TEXT NOT NULL,
    object_type TEXT NOT NULL CHECK(object_type IN ('work', 'recording')),
    object_id TEXT NOT NULL,
    right_type TEXT NOT NULL,
    territories_json TEXT NOT NULL,
    period_from TEXT NOT NULL,
    period_to TEXT,
    disputed_share REAL NOT NULL CHECK(disputed_share > 0 AND disputed_share <= 100.0),
    participants_json TEXT NOT NULL,
    evidence_sha256 TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open', 'in_negotiation', 'settled', 'rejected', 'closed')),
    current_proposal_version INTEGER NOT NULL DEFAULT 0,
    suspension_active INTEGER NOT NULL DEFAULT 1 CHECK(suspension_active IN (0, 1)),
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY(cliente_id) REFERENCES clients(cliente_id)
);
CREATE INDEX IF NOT EXISTS idx_disp_client ON zav_dispute_cases(cliente_id, status);

CREATE TABLE IF NOT EXISTS zav_dispute_proposals (
    case_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK(version >= 1),
    proposer_id TEXT NOT NULL,
    shares_breakdown_json TEXT NOT NULL,
    effective_mode TEXT NOT NULL CHECK(effective_mode IN ('future', 'retroactive')),
    effective_date TEXT NOT NULL,
    proposal_sha256 TEXT NOT NULL,
    approvals_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'accepted', 'superseded', 'rejected')),
    rejection_reason TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY(case_id, version),
    FOREIGN KEY(case_id) REFERENCES zav_dispute_cases(case_id)
);

CREATE TABLE IF NOT EXISTS zav_dispute_messages (
    message_id TEXT PRIMARY KEY NOT NULL,
    case_id TEXT NOT NULL,
    sender_id TEXT NOT NULL,
    message_text TEXT NOT NULL,
    attachment_sha256 TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY(case_id) REFERENCES zav_dispute_cases(case_id)
);

-- 6. Coda Durevole Istruzioni di Rettifica Contabile & Applicazioni Ledger (Fase 7A)
CREATE TABLE IF NOT EXISTS zav_adjustment_instructions (
    instruction_id TEXT PRIMARY KEY NOT NULL,
    origin_key TEXT UNIQUE NOT NULL,
    case_id TEXT NOT NULL,
    cliente_id TEXT NOT NULL,
    object_id TEXT NOT NULL,
    right_type TEXT NOT NULL,
    territory TEXT NOT NULL,
    retroactive_from TEXT NOT NULL,
    period_to TEXT,
    settled_shares_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending', 'applied', 'cancelled')),
    applied_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS zav_ledger_rectifications (
    rectification_id TEXT PRIMARY KEY NOT NULL,
    instruction_id TEXT NOT NULL REFERENCES zav_adjustment_instructions(instruction_id),
    riga_id TEXT NOT NULL,
    beneficiario TEXT NOT NULL,
    share_percent REAL NOT NULL,
    amount_eur REAL NOT NULL,
    applied_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(instruction_id, riga_id, beneficiario)
);

-- 7. Attestazioni On-Chain Soulbound ERC-5192 (Fase 7B & Schema v10)
CREATE TABLE IF NOT EXISTS zav_nft_attestations (
    attestation_id TEXT PRIMARY KEY NOT NULL,
    agreement_id TEXT NOT NULL,
    agreement_version INTEGER NOT NULL,
    token_id INTEGER NOT NULL,
    contract_address TEXT NOT NULL,
    chain_id INTEGER NOT NULL,
    owner_wallet TEXT NOT NULL,
    commitment_hash TEXT NOT NULL,
    private_salt TEXT NOT NULL,
    tx_hash TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('minted', 'revoked')),
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(agreement_id, agreement_version)
);

CREATE TABLE IF NOT EXISTS zav_nft_attestation_jobs (
    job_id TEXT PRIMARY KEY NOT NULL,
    idempotency_key TEXT UNIQUE NOT NULL,
    cliente_id TEXT NOT NULL REFERENCES clients(cliente_id),
    agreement_id TEXT NOT NULL,
    agreement_version INTEGER NOT NULL CHECK(agreement_version >= 1),
    network_mode TEXT NOT NULL CHECK(network_mode IN ('local_simulation','local_evm_rpc','public_testnet_rpc')),
    chain_id INTEGER NOT NULL,
    contract_address TEXT NOT NULL,
    owner_wallet TEXT NOT NULL,
    commitment_hash TEXT NOT NULL CHECK(length(commitment_hash)=64),
    private_salt TEXT NOT NULL,
    commitment_version TEXT NOT NULL DEFAULT 'v1',
    issuance_id_hash TEXT NOT NULL CHECK(length(issuance_id_hash)=64),
    status TEXT NOT NULL CHECK(status IN ('queued','submitted','confirmed','failed','reconciled')),
    token_id INTEGER,
    tx_hash TEXT,
    block_number INTEGER,
    rpc_endpoint TEXT,
    receipt_json TEXT NOT NULL DEFAULT '{}',
    supersedes_job_id TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(cliente_id, agreement_id, agreement_version, network_mode)
);

CREATE TABLE IF NOT EXISTS zav_payment_transactions (
    idempotency_key TEXT PRIMARY KEY NOT NULL,
    payment_id TEXT UNIQUE NOT NULL,
    provider_name TEXT NOT NULL,
    payment_mode TEXT NOT NULL CHECK(payment_mode IN ('local_simulation','sandbox_provider')),
    provider_charge_id TEXT UNIQUE NOT NULL,
    provider_receipt_id TEXT UNIQUE,
    invoice_id TEXT UNIQUE NOT NULL,
    cliente_id TEXT NOT NULL REFERENCES clients(cliente_id),
    agreement_id TEXT NOT NULL,
    agreement_version INTEGER NOT NULL DEFAULT 1 CHECK(agreement_version >= 1),
    initiator_id TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK(amount_cents >= 0),
    currency TEXT NOT NULL DEFAULT 'EUR',
    status TEXT NOT NULL CHECK(status IN ('pending','authorized','settled','failed','refunded')),
    receipt_sha256 TEXT CHECK(receipt_sha256 IS NULL OR length(receipt_sha256)=64),
    receipt_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    settled_at TEXT,
    UNIQUE(cliente_id, agreement_id, agreement_version, initiator_id, payment_mode)
);

CREATE TABLE IF NOT EXISTS zav_payment_webhook_events (
    event_id TEXT PRIMARY KEY NOT NULL,
    provider_name TEXT NOT NULL,
    payment_mode TEXT NOT NULL CHECK(payment_mode IN ('local_simulation','sandbox_provider')),
    idempotency_key TEXT NOT NULL REFERENCES zav_payment_transactions(idempotency_key),
    provider_charge_id TEXT NOT NULL,
    event_type TEXT NOT NULL CHECK(event_type IN ('charge.authorized','charge.settled','charge.failed','charge.refunded')),
    signature_verified INTEGER NOT NULL CHECK(signature_verified IN (0,1)),
    payload_sha256 TEXT NOT NULL CHECK(length(payload_sha256)=64),
    payload_json TEXT NOT NULL,
    processing_status TEXT NOT NULL CHECK(processing_status IN ('processed','duplicate_ignored','rejected')),
    received_at TEXT NOT NULL DEFAULT (datetime('now'))
);
