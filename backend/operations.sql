-- Operational records start empty. Demo status strings are never acceptance evidence.
CREATE TABLE users (
    user_id TEXT PRIMARY KEY NOT NULL, auth_issuer TEXT NOT NULL, auth_subject TEXT NOT NULL,
    is_global_admin INTEGER NOT NULL DEFAULT 0 CHECK(is_global_admin IN (0,1)),
    UNIQUE(auth_issuer,auth_subject)
);
CREATE TABLE client_access (
    cliente_id TEXT NOT NULL REFERENCES clients, user_id TEXT NOT NULL REFERENCES users,
    role TEXT NOT NULL, PRIMARY KEY(cliente_id,user_id,role)
);
CREATE TABLE sheet_replicas (
    replica_id TEXT PRIMARY KEY NOT NULL, cliente_id TEXT REFERENCES clients,
    scope TEXT NOT NULL CHECK(scope IN ('master','client')), spreadsheet_id TEXT NOT NULL UNIQUE,
    CHECK((scope='master')=(cliente_id IS NULL))
);
CREATE UNIQUE INDEX one_master ON sheet_replicas(scope) WHERE scope='master';
CREATE UNIQUE INDEX one_private_sheet ON sheet_replicas(cliente_id) WHERE scope='client';
CREATE TABLE replica_changes (
    change_id TEXT PRIMARY KEY NOT NULL, replica_id TEXT NOT NULL REFERENCES sheet_replicas,
    cliente_id TEXT NOT NULL REFERENCES clients, entity_type TEXT NOT NULL, entity_id TEXT NOT NULL,
    base_version INTEGER NOT NULL, delta_json TEXT NOT NULL, origin TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('pending','applied','conflict','rejected')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE media_files (
    file_id TEXT PRIMARY KEY NOT NULL, cliente_id TEXT NOT NULL REFERENCES clients, kind TEXT NOT NULL,
    original_name TEXT NOT NULL, byte_size INTEGER NOT NULL CHECK(byte_size>=0), sha256 TEXT NOT NULL CHECK(length(sha256)=64),
    revision INTEGER NOT NULL CHECK(revision>0), archive_path TEXT, remote_sha256 TEXT, verified_at TEXT,
    state TEXT NOT NULL CHECK(state IN ('received','queued','transferring','failed','verified','archived')),
    CHECK(state NOT IN ('verified','archived') OR (archive_path IS NOT NULL AND verified_at IS NOT NULL AND remote_sha256 IS NOT NULL AND remote_sha256=sha256)),
    UNIQUE(cliente_id,file_id)
);
CREATE TABLE recording_files (
    cliente_id TEXT NOT NULL, registrazione_id TEXT NOT NULL, file_id TEXT NOT NULL,
    PRIMARY KEY(registrazione_id,file_id), FOREIGN KEY(cliente_id,registrazione_id) REFERENCES recordings(cliente_id,registrazione_id),
    FOREIGN KEY(cliente_id,file_id) REFERENCES media_files(cliente_id,file_id)
);
CREATE TABLE release_files (
    cliente_id TEXT NOT NULL, uscita_id TEXT NOT NULL, file_id TEXT NOT NULL,
    PRIMARY KEY(uscita_id,file_id), FOREIGN KEY(cliente_id,uscita_id) REFERENCES releases(cliente_id,uscita_id),
    FOREIGN KEY(cliente_id,file_id) REFERENCES media_files(cliente_id,file_id)
);
CREATE TABLE agent_jobs (
    job_id TEXT PRIMARY KEY NOT NULL, cliente_id TEXT REFERENCES clients, worker TEXT NOT NULL,
    job_type TEXT NOT NULL, idempotency_key TEXT NOT NULL UNIQUE,
    state TEXT NOT NULL CHECK(state IN ('queued','running','done','failed','awaiting_approval')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts>=0), heartbeat_at TEXT, last_error TEXT
);
CREATE TABLE approval_snapshots (
    decision_id TEXT PRIMARY KEY NOT NULL, cliente_id TEXT NOT NULL REFERENCES clients, action TEXT NOT NULL,
    recipient TEXT NOT NULL, payload_sha256 TEXT NOT NULL CHECK(length(payload_sha256)=64),
    actor_id TEXT NOT NULL REFERENCES users, decision TEXT NOT NULL CHECK(decision IN ('approve','reject')),
    decided_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(cliente_id,decision_id)
);
CREATE TABLE submissions (
    submission_id TEXT PRIMARY KEY NOT NULL, cliente_id TEXT NOT NULL REFERENCES clients,
    family TEXT NOT NULL CHECK(family IN ('CWR','ERN','NR')), partner TEXT NOT NULL, profile TEXT NOT NULL,
    version TEXT NOT NULL, payload_file_id TEXT NOT NULL, decision_id TEXT, sent_at TEXT,
    CHECK(sent_at IS NULL OR decision_id IS NOT NULL),
    UNIQUE(cliente_id,submission_id), FOREIGN KEY(cliente_id,payload_file_id) REFERENCES media_files(cliente_id,file_id),
    FOREIGN KEY(cliente_id,decision_id) REFERENCES approval_snapshots(cliente_id,decision_id)
);
CREATE TABLE submission_items (
    cliente_id TEXT NOT NULL, submission_id TEXT NOT NULL, item_no INTEGER NOT NULL, opera_id TEXT,
    uscita_id TEXT, registrazione_id TEXT, status TEXT NOT NULL, receipt_file_id TEXT, partner_code TEXT,
    CHECK((opera_id IS NOT NULL)+(uscita_id IS NOT NULL)+(registrazione_id IS NOT NULL)=1),
    PRIMARY KEY(submission_id,item_no), FOREIGN KEY(cliente_id,submission_id) REFERENCES submissions(cliente_id,submission_id),
    FOREIGN KEY(cliente_id,opera_id) REFERENCES works(cliente_id,opera_id),
    FOREIGN KEY(cliente_id,uscita_id) REFERENCES releases(cliente_id,uscita_id),
    FOREIGN KEY(cliente_id,registrazione_id) REFERENCES recordings(cliente_id,registrazione_id),
    FOREIGN KEY(cliente_id,receipt_file_id) REFERENCES media_files(cliente_id,file_id)
);
CREATE UNIQUE INDEX contract_tenant ON contracts(cliente_id,contratto_id);
CREATE TABLE contract_versions (
    cliente_id TEXT NOT NULL, contratto_id TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision>0),
    file_id TEXT NOT NULL, PRIMARY KEY(cliente_id,contratto_id,revision),
    FOREIGN KEY(cliente_id,contratto_id) REFERENCES contracts(cliente_id,contratto_id),
    FOREIGN KEY(cliente_id,file_id) REFERENCES media_files(cliente_id,file_id)
);
CREATE TABLE signing_envelopes (
    envelope_id TEXT PRIMARY KEY NOT NULL, cliente_id TEXT NOT NULL, contratto_id TEXT NOT NULL, revision INTEGER NOT NULL,
    provider TEXT NOT NULL, provider_ref TEXT, final_file_id TEXT, UNIQUE(cliente_id,envelope_id),
    FOREIGN KEY(cliente_id,contratto_id,revision) REFERENCES contract_versions(cliente_id,contratto_id,revision),
    FOREIGN KEY(cliente_id,final_file_id) REFERENCES media_files(cliente_id,file_id)
);
CREATE TABLE signers (
    cliente_id TEXT NOT NULL, envelope_id TEXT NOT NULL, soggetto_id TEXT NOT NULL, position INTEGER NOT NULL CHECK(position>0),
    signed_at TEXT, receipt_file_id TEXT, PRIMARY KEY(envelope_id,soggetto_id),
    FOREIGN KEY(cliente_id,envelope_id) REFERENCES signing_envelopes(cliente_id,envelope_id),
    FOREIGN KEY(cliente_id,soggetto_id) REFERENCES subjects(cliente_id,soggetto_id),
    FOREIGN KEY(cliente_id,receipt_file_id) REFERENCES media_files(cliente_id,file_id)
);
CREATE UNIQUE INDEX event_tenant ON booking_events(cliente_id,evento_id);
CREATE TABLE engagements (
    cliente_id TEXT NOT NULL, evento_id TEXT NOT NULL, soggetto_id TEXT NOT NULL, role TEXT NOT NULL,
    PRIMARY KEY(cliente_id,evento_id,soggetto_id,role),
    FOREIGN KEY(cliente_id,evento_id) REFERENCES booking_events(cliente_id,evento_id),
    FOREIGN KEY(cliente_id,soggetto_id) REFERENCES subjects(cliente_id,soggetto_id)
);
CREATE TABLE live_cases (
    case_id TEXT PRIMARY KEY NOT NULL, cliente_id TEXT NOT NULL, evento_id TEXT NOT NULL,
    event_revision INTEGER NOT NULL, status TEXT NOT NULL, protocol TEXT, receipt_file_id TEXT,
    FOREIGN KEY(cliente_id,evento_id) REFERENCES booking_events(cliente_id,evento_id),
    FOREIGN KEY(cliente_id,receipt_file_id) REFERENCES media_files(cliente_id,file_id)
);
CREATE TABLE youtube_accounts (
    cliente_id TEXT NOT NULL REFERENCES clients, account_ref TEXT NOT NULL, PRIMARY KEY(cliente_id,account_ref)
);
CREATE TABLE youtube_channels (
    cliente_id TEXT NOT NULL, channel_id TEXT NOT NULL, account_ref TEXT NOT NULL,
    PRIMARY KEY(cliente_id,channel_id), FOREIGN KEY(cliente_id,account_ref) REFERENCES youtube_accounts
);
CREATE TABLE youtube_videos (
    cliente_id TEXT NOT NULL, video_id TEXT NOT NULL, channel_id TEXT NOT NULL, title TEXT NOT NULL,
    PRIMARY KEY(cliente_id,video_id), FOREIGN KEY(cliente_id,channel_id) REFERENCES youtube_channels
);
CREATE TABLE youtube_video_recordings (
    cliente_id TEXT NOT NULL, video_id TEXT NOT NULL, registrazione_id TEXT NOT NULL,
    PRIMARY KEY(cliente_id,video_id,registrazione_id), FOREIGN KEY(cliente_id,video_id) REFERENCES youtube_videos,
    FOREIGN KEY(cliente_id,registrazione_id) REFERENCES recordings(cliente_id,registrazione_id)
);
CREATE TABLE adsense_finalized (
    cliente_id TEXT NOT NULL, account_ref TEXT NOT NULL, source_row TEXT NOT NULL, period TEXT NOT NULL,
    currency TEXT NOT NULL, amount_minor INTEGER NOT NULL CHECK(typeof(amount_minor)='integer'), currency_decimals INTEGER NOT NULL CHECK(currency_decimals BETWEEN 0 AND 4),
    file_id TEXT NOT NULL, PRIMARY KEY(cliente_id,account_ref,file_id,source_row),
    FOREIGN KEY(cliente_id,account_ref) REFERENCES youtube_accounts,
    FOREIGN KEY(cliente_id,file_id) REFERENCES media_files(cliente_id,file_id)
);
CREATE TABLE source_statements (
    import_id TEXT NOT NULL PRIMARY KEY REFERENCES royalty_imports,
    cliente_id TEXT NOT NULL REFERENCES clients, catalogo_id TEXT NOT NULL,
    provider_account TEXT NOT NULL, provider TEXT NOT NULL, sha256 TEXT NOT NULL CHECK(length(sha256)=64),
    period TEXT NOT NULL, currency TEXT NOT NULL, content BLOB NOT NULL,
    FOREIGN KEY(cliente_id,catalogo_id) REFERENCES catalogs(cliente_id,catalogo_id),
    UNIQUE(cliente_id,catalogo_id,provider,provider_account,sha256)
);
CREATE TABLE statement_rows (
    import_id TEXT NOT NULL REFERENCES source_statements, source_row INTEGER NOT NULL CHECK(source_row>=2),
    riga_id TEXT NOT NULL UNIQUE REFERENCES royalty_lines, net_cents INTEGER NOT NULL CHECK(typeof(net_cents)='integer'),
    PRIMARY KEY(import_id,source_row)
);
CREATE TABLE statement_parts (
    riga_id TEXT NOT NULL REFERENCES statement_rows(riga_id), beneficiary TEXT NOT NULL, amount_cents INTEGER NOT NULL CHECK(typeof(amount_cents)='integer'),
    PRIMARY KEY(riga_id,beneficiary)
);
CREATE TRIGGER approval_requires_admin BEFORE INSERT ON approval_snapshots
WHEN NOT EXISTS (SELECT 1 FROM users WHERE user_id=NEW.actor_id AND is_global_admin=1)
BEGIN
    SELECT RAISE(ABORT,'Decisione riservata all amministratore');
END;
CREATE TRIGGER approval_immutable BEFORE UPDATE ON approval_snapshots
BEGIN
    SELECT RAISE(ABORT,'Registrare una nuova decisione');
END;
CREATE TRIGGER approval_retain BEFORE DELETE ON approval_snapshots
BEGIN
    SELECT RAISE(ABORT,'Conservare la decisione');
END;
CREATE VIEW authorized_submissions AS
SELECT s.submission_id FROM submissions s
JOIN approval_snapshots a ON a.cliente_id=s.cliente_id AND a.decision_id=s.decision_id
JOIN media_files f ON f.cliente_id=s.cliente_id AND f.file_id=s.payload_file_id
WHERE a.decision='approve' AND a.action=s.family AND a.recipient=s.partner AND a.payload_sha256=f.sha256;
CREATE TRIGGER submission_sent_insert AFTER INSERT ON submissions
WHEN NEW.sent_at IS NOT NULL AND NOT EXISTS (SELECT 1 FROM authorized_submissions WHERE submission_id=NEW.submission_id)
BEGIN
    SELECT RAISE(ABORT,'Approvazione del payload e destinatario richiesta');
END;
CREATE TRIGGER submission_sent_update AFTER UPDATE ON submissions
WHEN NEW.sent_at IS NOT NULL AND NOT EXISTS (SELECT 1 FROM authorized_submissions WHERE submission_id=NEW.submission_id)
BEGIN
    SELECT RAISE(ABORT,'Approvazione del payload e destinatario richiesta');
END;
