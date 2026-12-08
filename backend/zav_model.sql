-- Schema di integrazione ZAV Fase 2: Modello Musicale, Accordi, Concessioni Territoriali e Cronologia Eventi a Doppia Data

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
    territories_included TEXT NOT NULL, -- Elenco ISO (es. IT,FR,DE o ["IT","FR"])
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
-- Un evento di correzione aggiunge una riga immutabile; una vecchia copia non annulla un evento successivo.
CREATE TABLE IF NOT EXISTS right_ledger_events (
    event_id TEXT PRIMARY KEY NOT NULL,
    cliente_id TEXT NOT NULL,
    object_type TEXT NOT NULL CHECK(object_type IN ('work', 'recording', 'agreement', 'grant')),
    object_id TEXT NOT NULL,
    event_type TEXT NOT NULL CHECK(event_type IN ('proposed', 'accepted', 'rejected', 'disputed', 'amended', 'revoked', 'expired')),
    expected_version INTEGER NOT NULL DEFAULT 1,
    registered_at TEXT NOT NULL DEFAULT (datetime('now')), -- Tempo di registrazione nel sistema
    effective_at TEXT NOT NULL,                           -- Tempo di efficacia giuridica/operativa
    actor_id TEXT NOT NULL,
    correlation_id TEXT,
    proof_sha256 TEXT,
    payload_json TEXT NOT NULL,
    FOREIGN KEY(cliente_id) REFERENCES clients(cliente_id)
);
CREATE INDEX IF NOT EXISTS idx_evt_timeline ON right_ledger_events(cliente_id, object_id, effective_at);
CREATE INDEX IF NOT EXISTS idx_evt_reg ON right_ledger_events(registered_at);