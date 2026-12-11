"""Produce a validated staging database from a consistent SQLite snapshot."""
import argparse
import os
from pathlib import Path
import sqlite3
import tempfile


def publish_new(target, build):
    """Atomically publish a complete file, never replacing an existing target."""
    target = Path(target)
    if target.exists():
        raise FileExistsError(target)
    with tempfile.TemporaryDirectory(prefix=".oma-", dir=target.parent) as tmp:
        path = Path(tmp) / "staging.sqlite"
        build(path)
        os.link(path, target)


PARENTS = {
    "subjects": ["FOREIGN KEY(cliente_id) REFERENCES clients(cliente_id)",
                 "UNIQUE(cliente_id,soggetto_id)"],
    "works": ["FOREIGN KEY(cliente_id) REFERENCES clients(cliente_id)", "UNIQUE(cliente_id,opera_id)"],
    "releases": ["FOREIGN KEY(cliente_id) REFERENCES clients(cliente_id)", "UNIQUE(cliente_id,uscita_id)"],
    "recordings": ["FOREIGN KEY(cliente_id,catalogo_id) REFERENCES catalogs(cliente_id,catalogo_id)",
                   "FOREIGN KEY(cliente_id,artista_id) REFERENCES subjects(cliente_id,soggetto_id)",
                   "UNIQUE(cliente_id,registrazione_id)", "UNIQUE(catalogo_id,isrc_normalized)"],
    "work_codes": ["FOREIGN KEY(opera_id) REFERENCES works(opera_id)", "UNIQUE(opera_id,ente,codice,tipo)"],
    "work_shares": ["CHECK(num_dem>=0 AND den_dem>0 AND num_dem<=den_dem AND drm_percento BETWEEN 0 AND 100)"],
    "recording_works": ["UNIQUE(registrazione_id,opera_id,ordine)", "CHECK(ordine>0)"],
    "tracklist": ["UNIQUE(uscita_id,disco,posizione)", "CHECK(disco>0 AND posizione>0)"],
}
# Anchor each relation to the tenant that owns both end points.
BRIDGES = {
    "work_shares": [("works", "opera_id"), ("subjects", "soggetto_id")],
    "recording_works": [("recordings", "registrazione_id"), ("works", "opera_id")],
    "tracklist": [("releases", "uscita_id"), ("recordings", "registrazione_id")],
}


def migrate(conn):
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version not in (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14):
        raise ValueError(f"Versione schema sconosciuta: {version}")
    if version == 0:
        conn.execute("CREATE UNIQUE INDEX oma_catalog_client ON catalogs(cliente_id,catalogo_id)")
        for table, constraints in PARENTS.items():
            schema = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
                                  (table,)).fetchone()[0]
            idx = [r[0] for r in conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL", (table,))]
            fields = [r[1] for r in conn.execute(f'PRAGMA table_info({table})')]
            projection = ["old." + col for col in fields]
            additions = list(constraints)
            if table in BRIDGES:
                additions.insert(0, "cliente_id TEXT NOT NULL")
                fields.append("cliente_id")
                parent, key = BRIDGES[table][0]
                projection.append(f"(SELECT cliente_id FROM {parent} WHERE {key}=old.{key})")
                for parent, key in BRIDGES[table]:
                    additions.append(f"FOREIGN KEY(cliente_id,{key}) REFERENCES {parent}(cliente_id,{key})")
            definition = schema[schema.index("("):schema.rindex(")")]
            conn.execute(f"CREATE TABLE stage_{table} {definition}," + ",".join(additions) + ")")
            conn.execute(f"INSERT INTO stage_{table} ({','.join(fields)}) SELECT {','.join(projection)} FROM {table} AS old")
            conn.execute(f"DROP TABLE {table}")
            conn.execute(f"ALTER TABLE stage_{table} RENAME TO {table}")
            for sql in idx:
                conn.execute(sql)
        conn.execute("""
            CREATE TABLE neighboring_rights (
                rapporto_id TEXT PRIMARY KEY NOT NULL,
                cliente_id TEXT NOT NULL,
                registrazione_id TEXT NOT NULL,
                soggetto_id TEXT NOT NULL,
                vista TEXT NOT NULL CHECK(vista IN ('Produttore','AIE')),
                ruolo TEXT NOT NULL,
                mandato TEXT,
                territorio TEXT NOT NULL,
                dal TEXT NOT NULL,
                al TEXT CHECK(al IS NULL OR al>=dal),
                stato_pratica TEXT NOT NULL DEFAULT 'Bozza',
                ricevuta TEXT,
                FOREIGN KEY(cliente_id, registrazione_id) REFERENCES recordings(cliente_id, registrazione_id),
                FOREIGN KEY(cliente_id, soggetto_id) REFERENCES subjects(cliente_id, soggetto_id)
            )
        """)
        conn.execute("CREATE INDEX oma_nr_recording ON neighboring_rights(registrazione_id)")
        sql = Path(__file__).with_name("operations.sql").read_text(encoding="utf-8")
        statement = ""
        for line in sql.splitlines(keepends=True):
            statement += line
            if sqlite3.complete_statement(statement):
                conn.execute(statement)
                statement = ""
        if statement.strip():
            raise ValueError("Definizione SQL incompleta")
        conn.execute("PRAGMA user_version=1")
    if version < 2:
        invalid = conn.execute("""SELECT id FROM work_shares WHERE
            cwr_dem_5char IS NULL OR cwr_drm_5char IS NULL OR
            cwr_dem_5char NOT GLOB '[0-9][0-9][0-9][0-9][0-9]' OR
            cwr_drm_5char NOT GLOB '[0-9][0-9][0-9][0-9][0-9]' LIMIT 1""").fetchone()
        if invalid:
            raise ValueError(f"Invalid CWR import at share {invalid[0]}")
        statement = ""
        for line in Path(__file__).with_name("cwr.sql").read_text().splitlines(True):
            statement += line
            if sqlite3.complete_statement(statement):
                conn.execute(statement)
                statement = ""
        conn.execute("PRAGMA user_version=2")
    if version < 3:
        for statement in Path(__file__).with_name("distribution.sql").read_text().split(";"):
            if statement.strip():
                conn.execute(statement)
        conn.execute("PRAGMA user_version=3")
    if version < 4:
        zav_sql_path = Path(__file__).with_name("zav_model.sql")
        if zav_sql_path.exists():
            statement = ""
            for line in zav_sql_path.read_text(encoding="utf-8").splitlines(True):
                statement += line
                if sqlite3.complete_statement(statement):
                    conn.execute(statement)
                    statement = ""
        conn.execute("PRAGMA user_version=4")
    if version < 5:
        conn.execute("""CREATE TABLE zav_verified_accounts (
            cliente_id TEXT NOT NULL, user_id TEXT NOT NULL REFERENCES users(user_id),
            soggetto_id TEXT NOT NULL, premium INTEGER NOT NULL DEFAULT 0 CHECK(premium IN (0,1)),
            PRIMARY KEY(cliente_id,user_id),
            FOREIGN KEY(cliente_id,soggetto_id) REFERENCES subjects(cliente_id,soggetto_id))""")
        conn.execute("""CREATE TABLE zav_master_permissions (
            cliente_id TEXT NOT NULL, soggetto_id TEXT NOT NULL, registrazione_id TEXT NOT NULL,
            territory TEXT NOT NULL, capability TEXT NOT NULL CHECK(capability IN ('deliver','download_original')),
            valid_from TEXT NOT NULL, valid_to TEXT CHECK(valid_to IS NULL OR valid_to >= valid_from),
            evidence_sha256 TEXT NOT NULL CHECK(length(evidence_sha256)=64),
            PRIMARY KEY(cliente_id,soggetto_id,registrazione_id,territory,capability,valid_from),
            FOREIGN KEY(cliente_id,soggetto_id) REFERENCES subjects(cliente_id,soggetto_id),
            FOREIGN KEY(cliente_id,registrazione_id) REFERENCES recordings(cliente_id,registrazione_id))""")
        conn.execute("PRAGMA user_version=5")
    if version < 6:
        conn.execute("""CREATE TABLE IF NOT EXISTS zav_subject_verifications (
            verification_id TEXT PRIMARY KEY NOT NULL,
            cliente_id TEXT NOT NULL,
            soggetto_id TEXT NOT NULL,
            subject_type TEXT NOT NULL CHECK(subject_type IN ('individual','company')),
            status TEXT NOT NULL CHECK(status IN ('pending','verified','revoked','rejected')),
            proof_type TEXT NOT NULL,
            proof_sha256 TEXT NOT NULL CHECK(length(proof_sha256)=64),
            representative_soggetto_id TEXT,
            verified_at TEXT,
            revoked_at TEXT,
            revocation_reason TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY(cliente_id, soggetto_id) REFERENCES subjects(cliente_id, soggetto_id)
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS zav_account_representations (
            rep_id TEXT PRIMARY KEY NOT NULL,
            cliente_id TEXT NOT NULL,
            user_id TEXT NOT NULL REFERENCES users(user_id),
            soggetto_id TEXT NOT NULL,
            access_scope TEXT NOT NULL DEFAULT 'rightsholder' CHECK(access_scope IN ('operator','rightsholder','external_partner')),
            premium INTEGER NOT NULL DEFAULT 0 CHECK(premium IN (0,1)),
            status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','revoked')),
            evidence_sha256 TEXT NOT NULL CHECK(length(evidence_sha256)=64),
            valid_from TEXT NOT NULL,
            valid_to TEXT CHECK(valid_to IS NULL OR valid_to >= valid_from),
            revoked_at TEXT,
            revocation_reason TEXT,
            UNIQUE(cliente_id, user_id, soggetto_id),
            FOREIGN KEY(cliente_id, soggetto_id) REFERENCES subjects(cliente_id, soggetto_id)
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS zav_master_delegations (
            delegation_id TEXT PRIMARY KEY NOT NULL,
            cliente_id TEXT NOT NULL,
            grantor_soggetto_id TEXT NOT NULL,
            grantee_soggetto_id TEXT NOT NULL,
            registrazione_id TEXT NOT NULL,
            territory TEXT NOT NULL,
            capability TEXT NOT NULL CHECK(capability IN ('preview_listen','deliver','download_original')),
            can_subdelegate INTEGER NOT NULL DEFAULT 0 CHECK(can_subdelegate IN (0,1)),
            parent_delegation_id TEXT REFERENCES zav_master_delegations(delegation_id),
            evidence_sha256 TEXT NOT NULL CHECK(length(evidence_sha256)=64),
            valid_from TEXT NOT NULL,
            valid_to TEXT CHECK(valid_to IS NULL OR valid_to >= valid_from),
            status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','revoked')),
            revoked_at TEXT,
            revocation_reason TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY(cliente_id, grantor_soggetto_id) REFERENCES subjects(cliente_id, soggetto_id),
            FOREIGN KEY(cliente_id, grantee_soggetto_id) REFERENCES subjects(cliente_id, soggetto_id),
            FOREIGN KEY(cliente_id, registrazione_id) REFERENCES recordings(cliente_id, registrazione_id)
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS zav_client_plans (
            cliente_id TEXT PRIMARY KEY NOT NULL REFERENCES clients(cliente_id),
            plan_tier TEXT NOT NULL DEFAULT 'free' CHECK(plan_tier IN ('free','pro','enterprise')),
            max_tracks INTEGER NOT NULL DEFAULT 12 CHECK(max_tracks >= 1),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        )""")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_zav_rep_user ON zav_account_representations(user_id, cliente_id, status)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_zav_del_grantee ON zav_master_delegations(cliente_id, grantee_soggetto_id, registrazione_id, status)")
        conn.execute("PRAGMA user_version=6")
    if version < 7:
        conn.execute("""CREATE TABLE IF NOT EXISTS zav_agreement_documents (
            cliente_id TEXT NOT NULL,
            agreement_id TEXT NOT NULL,
            agreement_version INTEGER NOT NULL CHECK(agreement_version >= 1),
            form_type TEXT NOT NULL CHECK(form_type IN ('ROY','DST','LIC','OWN','PUB','SUB','NR')),
            filename TEXT NOT NULL,
            mime_type TEXT NOT NULL DEFAULT 'application/pdf',
            original_sha256 TEXT NOT NULL CHECK(length(original_sha256)=64),
            byte_size INTEGER NOT NULL CHECK(byte_size > 0),
            storage_relpath TEXT NOT NULL,
            wrapped_key_b64 TEXT NOT NULL,
            doc_nonce_b64 TEXT NOT NULL,
            ciphertext_sha256 TEXT NOT NULL CHECK(length(ciphertext_sha256)=64),
            deposited_by TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            PRIMARY KEY(cliente_id, agreement_id, agreement_version),
            FOREIGN KEY(agreement_id, agreement_version) REFERENCES agreements(agreement_id, version)
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS zav_private_read_audit (
            audit_id TEXT PRIMARY KEY NOT NULL,
            cliente_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            soggetto_id TEXT,
            resource_type TEXT NOT NULL CHECK(resource_type IN ('agreement_document','package_private','statement_extract','master_original')),
            resource_id TEXT NOT NULL,
            territory TEXT,
            decision TEXT NOT NULL CHECK(decision IN ('allow','deny')),
            reason TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS zav_economic_splits (
            split_id TEXT PRIMARY KEY NOT NULL,
            cliente_id TEXT NOT NULL,
            domain TEXT NOT NULL CHECK(domain IN ('master','nr_producer','nr_aie','publishing')),
            object_type TEXT NOT NULL CHECK(object_type IN ('recording','work')),
            object_id TEXT NOT NULL,
            soggetto_id TEXT NOT NULL,
            territory TEXT NOT NULL,
            share_bps INTEGER NOT NULL CHECK(share_bps > 0 AND share_bps <= 10000),
            valid_from TEXT NOT NULL,
            valid_to TEXT CHECK(valid_to IS NULL OR valid_to >= valid_from),
            source_agreement_id TEXT,
            status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','disputed')),
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY(cliente_id, soggetto_id) REFERENCES subjects(cliente_id, soggetto_id)
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS zav_accounting_periods (
            cliente_id TEXT NOT NULL,
            periodo TEXT NOT NULL,
            currency TEXT NOT NULL DEFAULT 'EUR',
            status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','closed','reopened')),
            close_count INTEGER NOT NULL DEFAULT 0,
            reopen_count INTEGER NOT NULL DEFAULT 0,
            closed_at TEXT,
            reopened_at TEXT,
            reopen_reason TEXT,
            PRIMARY KEY(cliente_id, periodo, currency),
            FOREIGN KEY(cliente_id) REFERENCES clients(cliente_id)
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS zav_accounting_lines (
            line_id TEXT PRIMARY KEY NOT NULL,
            idempotency_key TEXT UNIQUE NOT NULL,
            cliente_id TEXT NOT NULL,
            domain TEXT NOT NULL CHECK(domain IN ('master','nr_producer','nr_aie','publishing')),
            line_type TEXT NOT NULL DEFAULT 'usage' CHECK(line_type IN ('usage','reversal','reopening_adjustment')),
            original_line_id TEXT REFERENCES zav_accounting_lines(line_id),
            object_type TEXT NOT NULL CHECK(object_type IN ('recording','work')),
            object_id TEXT NOT NULL,
            territory TEXT NOT NULL,
            periodo TEXT NOT NULL,
            usage_date TEXT NOT NULL,
            currency TEXT NOT NULL DEFAULT 'EUR',
            net_cents INTEGER NOT NULL,
            allocated_cents INTEGER NOT NULL,
            suspended_cents INTEGER NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('allocated','partial_suspended','suspended','reversed')),
            note TEXT DEFAULT '',
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY(cliente_id) REFERENCES clients(cliente_id)
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS zav_accounting_allocations (
            alloc_id TEXT PRIMARY KEY NOT NULL,
            line_id TEXT NOT NULL REFERENCES zav_accounting_lines(line_id),
            cliente_id TEXT NOT NULL,
            domain TEXT NOT NULL CHECK(domain IN ('master','nr_producer','nr_aie','publishing')),
            object_type TEXT NOT NULL CHECK(object_type IN ('recording','work')),
            object_id TEXT NOT NULL,
            soggetto_id TEXT NOT NULL,
            territory TEXT NOT NULL,
            periodo TEXT NOT NULL,
            usage_date TEXT NOT NULL,
            currency TEXT NOT NULL DEFAULT 'EUR',
            share_bps INTEGER NOT NULL,
            amount_cents INTEGER NOT NULL,
            allocation_kind TEXT NOT NULL DEFAULT 'standard' CHECK(allocation_kind IN ('standard','reversal','reopening_adjustment')),
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY(cliente_id, soggetto_id) REFERENCES subjects(cliente_id, soggetto_id)
        )""")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_zav_splits_lookup ON zav_economic_splits(cliente_id, domain, object_type, object_id, territory, valid_from)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_zav_acc_lines_period ON zav_accounting_lines(cliente_id, periodo, currency, domain)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_zav_acc_alloc_subj ON zav_accounting_allocations(cliente_id, soggetto_id, periodo, domain)")
        conn.execute("PRAGMA user_version=7")
    if version < 8:
        conn.execute("""CREATE TABLE IF NOT EXISTS zav_agreement_signatures (
            agreement_id TEXT NOT NULL,
            version INTEGER NOT NULL CHECK(version >= 1),
            cliente_id TEXT NOT NULL,
            signer_soggetto_id TEXT NOT NULL,
            signer_user_id TEXT,
            signer_role TEXT NOT NULL CHECK(signer_role IN ('initiator','partner')),
            terms_sha256 TEXT NOT NULL CHECK(length(terms_sha256)=64),
            signature_proof_sha256 TEXT NOT NULL CHECK(length(signature_proof_sha256)=64),
            signed_on TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            PRIMARY KEY(agreement_id, version, signer_soggetto_id),
            FOREIGN KEY(agreement_id, version) REFERENCES agreements(agreement_id, version)
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS zav_billing_charges (
            idempotency_key TEXT PRIMARY KEY NOT NULL,
            charge_id TEXT UNIQUE NOT NULL,
            invoice_id TEXT UNIQUE NOT NULL,
            cliente_id TEXT NOT NULL,
            agreement_id TEXT NOT NULL,
            initiator_id TEXT NOT NULL,
            amount_cents INTEGER NOT NULL CHECK(amount_cents >= 0),
            currency TEXT NOT NULL DEFAULT 'EUR',
            status TEXT NOT NULL DEFAULT 'settled',
            charged_at TEXT NOT NULL DEFAULT (datetime('now'))
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS zav_consent_proofs (
            party_id TEXT NOT NULL,
            cliente_id TEXT,
            consent_version TEXT NOT NULL,
            actor_user_id TEXT,
            consent_proof_sha256 TEXT NOT NULL CHECK(length(consent_proof_sha256)=64),
            consented_at TEXT NOT NULL DEFAULT (datetime('now')),
            PRIMARY KEY(party_id, consent_version)
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS zav_dispute_approval_proofs (
            case_id TEXT NOT NULL,
            version INTEGER NOT NULL CHECK(version >= 1),
            party_id TEXT NOT NULL,
            actor_user_id TEXT,
            proposal_sha256 TEXT NOT NULL CHECK(length(proposal_sha256)=64),
            approval_proof_sha256 TEXT NOT NULL CHECK(length(approval_proof_sha256)=64),
            approved_at TEXT NOT NULL DEFAULT (datetime('now')),
            PRIMARY KEY(case_id, version, party_id),
            FOREIGN KEY(case_id, version) REFERENCES zav_dispute_proposals(case_id, version)
        )""")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_zav_bill_agr ON zav_billing_charges(cliente_id, agreement_id)")
        conn.execute("PRAGMA user_version=8")
    if version < 9:
        conn.execute("""CREATE TABLE IF NOT EXISTS zav_partner_identities (
            identity_id TEXT PRIMARY KEY NOT NULL,
            cliente_id TEXT NOT NULL REFERENCES clients(cliente_id),
            role TEXT NOT NULL CHECK(role IN ('sender','society','partner','dsp')),
            code TEXT NOT NULL,
            legal_name TEXT NOT NULL,
            dpid TEXT,
            ipi_name_number TEXT,
            cisac_society_code TEXT,
            isni TEXT,
            active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(cliente_id, role, code)
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS zav_recording_credits (
            credit_id TEXT PRIMARY KEY NOT NULL,
            cliente_id TEXT NOT NULL,
            registrazione_id TEXT NOT NULL,
            soggetto_id TEXT,
            contributor_name TEXT NOT NULL,
            role TEXT NOT NULL,
            ipi_code TEXT,
            isni TEXT,
            sequence_no INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY(cliente_id, registrazione_id) REFERENCES recordings(cliente_id, registrazione_id)
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS zav_dsp_links (
            link_id TEXT PRIMARY KEY NOT NULL,
            cliente_id TEXT NOT NULL REFERENCES clients(cliente_id),
            entity_type TEXT NOT NULL CHECK(entity_type IN ('release','recording')),
            entity_id TEXT NOT NULL,
            dsp_name TEXT NOT NULL,
            url TEXT NOT NULL,
            external_id TEXT,
            status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','inactive')),
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(cliente_id, entity_type, entity_id, dsp_name)
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS zav_artwork_authorizations (
            auth_id TEXT PRIMARY KEY NOT NULL,
            cliente_id TEXT NOT NULL REFERENCES clients(cliente_id),
            entity_type TEXT NOT NULL CHECK(entity_type IN ('release','recording')),
            entity_id TEXT NOT NULL,
            file_id TEXT NOT NULL,
            rights_holder_id TEXT NOT NULL,
            territories TEXT NOT NULL DEFAULT 'WORLDWIDE',
            status TEXT NOT NULL DEFAULT 'authorized' CHECK(status IN ('authorized','revoked')),
            evidence_sha256 TEXT NOT NULL CHECK(length(evidence_sha256)=64),
            authorized_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(cliente_id, entity_type, entity_id, file_id)
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS zav_package_deliveries (
            delivery_id TEXT PRIMARY KEY NOT NULL,
            cliente_id TEXT NOT NULL REFERENCES clients(cliente_id),
            package_id TEXT NOT NULL,
            revision INTEGER NOT NULL CHECK(revision >= 1),
            recipient TEXT NOT NULL,
            source_package_sha256 TEXT NOT NULL CHECK(length(source_package_sha256)=64),
            xsd_status TEXT NOT NULL CHECK(xsd_status IN ('PASS','FAIL','SKIPPED')),
            xsd_diagnostics TEXT NOT NULL DEFAULT '',
            cwr_status TEXT NOT NULL CHECK(cwr_status IN ('PASS','FAIL','SKIPPED')),
            cwr_diagnostics TEXT NOT NULL DEFAULT '',
            partner_status TEXT NOT NULL DEFAULT 'pending' CHECK(partner_status IN ('pending','accepted','rejected')),
            partner_diagnostics TEXT NOT NULL DEFAULT '',
            reconstructed_summary_json TEXT NOT NULL DEFAULT '{}',
            imported_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(cliente_id, package_id, revision, recipient)
        )""")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_zav_cred_rec ON zav_recording_credits(cliente_id, registrazione_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_zav_dsp_ent ON zav_dsp_links(cliente_id, entity_type, entity_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_zav_deliv_pkg ON zav_package_deliveries(cliente_id, package_id, revision)")
        conn.execute("PRAGMA user_version=9")
    if version < 10:
        conn.execute("""CREATE TABLE IF NOT EXISTS zav_nft_attestation_jobs (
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
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS zav_payment_transactions (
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
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS zav_payment_webhook_events (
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
        )""")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_zav_nft_job_agr ON zav_nft_attestation_jobs(cliente_id, agreement_id, agreement_version)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_zav_pay_agr ON zav_payment_transactions(cliente_id, agreement_id, initiator_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_zav_pay_wh_idem ON zav_payment_webhook_events(idempotency_key, received_at)")
        conn.execute("PRAGMA user_version=10")
    if version < 11:
        conn.execute("""CREATE TABLE IF NOT EXISTS zav_identity_applications (
            application_id TEXT PRIMARY KEY NOT NULL,
            verification_id TEXT NOT NULL,
            cliente_id TEXT NOT NULL REFERENCES clients(cliente_id),
            applicant_user_id TEXT NOT NULL REFERENCES users(user_id),
            soggetto_id TEXT NOT NULL,
            subject_type TEXT NOT NULL CHECK(subject_type IN ('individual','company')),
            access_scope TEXT NOT NULL DEFAULT 'rightsholder' CHECK(access_scope IN ('operator','rightsholder','external_partner')),
            full_name TEXT NOT NULL,
            ipi_code TEXT,
            document_type TEXT NOT NULL,
            document_number TEXT NOT NULL,
            document_sha256 TEXT NOT NULL CHECK(length(document_sha256)=64),
            representative_soggetto_id TEXT,
            legal_rep_proof_type TEXT,
            legal_rep_proof_sha256 TEXT CHECK(legal_rep_proof_sha256 IS NULL OR length(legal_rep_proof_sha256)=64),
            company_registration_number TEXT,
            sample_works_json TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL CHECK(status IN ('submitted','under_review','approved','rejected','rights_enabled','revoked')),
            cost_eur REAL NOT NULL DEFAULT 0.0 CHECK(cost_eur = 0.0),
            reviewer_user_id TEXT REFERENCES users(user_id),
            review_checklist_json TEXT NOT NULL DEFAULT '{}',
            review_notes TEXT,
            reviewed_at TEXT,
            decided_by_user_id TEXT REFERENCES users(user_id),
            decision_reason TEXT,
            decision_proof_sha256 TEXT CHECK(decision_proof_sha256 IS NULL OR length(decision_proof_sha256)=64),
            decided_at TEXT,
            rights_enabled_by_user_id TEXT REFERENCES users(user_id),
            rights_enabled_at TEXT,
            rep_id TEXT,
            revoked_at TEXT,
            revocation_reason TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY(cliente_id, soggetto_id) REFERENCES subjects(cliente_id, soggetto_id),
            FOREIGN KEY(verification_id) REFERENCES zav_subject_verifications(verification_id)
        )""")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_zav_id_app_cli_st ON zav_identity_applications(cliente_id, status)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_zav_id_app_usr ON zav_identity_applications(applicant_user_id, status)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_zav_id_app_subj ON zav_identity_applications(cliente_id, soggetto_id)")
        # Baseline plan seeding for pre-existing large seed catalogs (>=13 tracks, i.e. >12) that have no plan row yet.
        # Any tenant with <= 12 managed tracks (or created later) starts on 'free' (paid plan required from track 13 upward).
        conn.execute("""
            INSERT OR IGNORE INTO zav_client_plans (cliente_id, plan_tier, max_tracks)
            SELECT cliente_id, 'pro', 12
            FROM recordings
            GROUP BY cliente_id
            HAVING COUNT(DISTINCT COALESCE(NULLIF(TRIM(isrc_normalized),''), registrazione_id)) > 12
        """)
        conn.execute("PRAGMA user_version=11")
    if version < 12:
        conn.execute("""CREATE TABLE IF NOT EXISTS zav_private_read_exceptions (
            exception_id TEXT PRIMARY KEY NOT NULL,
            cliente_id TEXT NOT NULL REFERENCES clients(cliente_id),
            beneficiary_user_id TEXT NOT NULL REFERENCES users(user_id),
            resource_type TEXT NOT NULL CHECK(resource_type IN ('agreement_document','package_private','statement_extract')),
            resource_key TEXT NOT NULL CHECK(length(trim(resource_key)) > 0 AND upper(trim(resource_key)) <> 'ALL'),
            approved_by_user_id TEXT NOT NULL REFERENCES users(user_id),
            reason TEXT NOT NULL,
            valid_from TEXT NOT NULL,
            expires_at TEXT NOT NULL CHECK(expires_at >= valid_from),
            status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','revoked')),
            revoked_at TEXT,
            revoked_by_user_id TEXT REFERENCES users(user_id),
            approval_proof_sha256 TEXT NOT NULL CHECK(length(approval_proof_sha256)=64),
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        )""")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_zav_priv_exc_lookup ON zav_private_read_exceptions(cliente_id, beneficiary_user_id, resource_type, resource_key, status)")
        conn.execute("PRAGMA user_version=12")
    if version < 13:
        # Align commercial free-tier ceiling to 12 tracks (paid plan required starting at track 13, "dalle 13 in su")
        conn.execute("UPDATE zav_client_plans SET max_tracks=12 WHERE plan_tier='free' AND max_tracks=13")
        conn.execute("PRAGMA user_version=13")
    if version < 14:
        # Server-side attested relationship between receiving tenant (cliente_id) and official partner DPID
        conn.execute("""CREATE TABLE IF NOT EXISTS zav_tenant_identities (
            binding_id TEXT PRIMARY KEY NOT NULL,
            cliente_id TEXT NOT NULL REFERENCES clients(cliente_id),
            organization_code TEXT NOT NULL,
            legal_name TEXT NOT NULL,
            dpid TEXT NOT NULL CHECK(length(trim(dpid)) > 0),
            ipi_name_number TEXT,
            active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
            attested_by_user_id TEXT NOT NULL REFERENCES users(user_id),
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(cliente_id, dpid)
        )""")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_zav_tenant_id_active_dpid ON zav_tenant_identities(dpid) WHERE active=1"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_zav_tenant_id_cli ON zav_tenant_identities(cliente_id, active)"
        )
        # Explicit, time-bounded, revocable delegation authorizing delegate_cliente_id to import packages addressed to principal_dpid
        conn.execute("""CREATE TABLE IF NOT EXISTS zav_import_delegations (
            delegation_id TEXT PRIMARY KEY NOT NULL,
            principal_cliente_id TEXT NOT NULL REFERENCES clients(cliente_id),
            principal_dpid TEXT NOT NULL CHECK(length(trim(principal_dpid)) > 0),
            delegate_cliente_id TEXT NOT NULL REFERENCES clients(cliente_id),
            scope_package_id TEXT,
            scope_source_cliente_id TEXT REFERENCES clients(cliente_id),
            granted_by_user_id TEXT NOT NULL REFERENCES users(user_id),
            reason TEXT NOT NULL,
            valid_from TEXT NOT NULL,
            expires_at TEXT NOT NULL CHECK(expires_at >= valid_from),
            status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','revoked')),
            revoked_at TEXT,
            revoked_by_user_id TEXT REFERENCES users(user_id),
            delegation_proof_sha256 TEXT NOT NULL CHECK(length(delegation_proof_sha256)=64),
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            CHECK(principal_cliente_id <> delegate_cliente_id)
        )""")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_zav_imp_del_lookup ON zav_import_delegations(delegate_cliente_id, principal_dpid, status)"
        )
        conn.execute("PRAGMA user_version=14")
    # Master Catalog reconciliation & alternative title tables (idempotent, preserves user_version=14)
    conn.execute("""CREATE TABLE IF NOT EXISTS zav_work_alt_titles (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        cliente_id TEXT NOT NULL REFERENCES clients(cliente_id),
        opera_id TEXT NOT NULL,
        alt_title TEXT NOT NULL,
        source TEXT NOT NULL DEFAULT 'SIAE',
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        UNIQUE(cliente_id, opera_id, alt_title),
        FOREIGN KEY(cliente_id, opera_id) REFERENCES works(cliente_id, opera_id)
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS zav_catalog_reviews (
        review_id TEXT PRIMARY KEY NOT NULL,
        cliente_id TEXT NOT NULL REFERENCES clients(cliente_id),
        category TEXT NOT NULL,
        identifier TEXT NOT NULL,
        artist TEXT NOT NULL DEFAULT '',
        question TEXT NOT NULL,
        option_1 TEXT NOT NULL,
        option_2 TEXT NOT NULL,
        spotify_url TEXT,
        spotify_track_id TEXT,
        decision TEXT CHECK(decision IS NULL OR decision IN ('option_1','option_2')),
        decided_by TEXT,
        decided_at TEXT,
        note TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_zav_work_alt ON zav_work_alt_titles(cliente_id, opera_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_zav_reviews_cli ON zav_catalog_reviews(cliente_id, category, decision)")
    conn.execute("""CREATE TABLE IF NOT EXISTS zav_playlists (
        playlist_id TEXT PRIMARY KEY NOT NULL,
        cliente_id TEXT NOT NULL REFERENCES clients(cliente_id),
        title TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        purpose TEXT NOT NULL DEFAULT 'Editorial',
        created_by TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now'))
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS zav_playlist_tracks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        playlist_id TEXT NOT NULL REFERENCES zav_playlists(playlist_id) ON DELETE CASCADE,
        cliente_id TEXT NOT NULL REFERENCES clients(cliente_id),
        posizione INTEGER NOT NULL CHECK(posizione > 0),
        registrazione_id TEXT NOT NULL,
        note TEXT NOT NULL DEFAULT '',
        added_at TEXT NOT NULL DEFAULT (datetime('now')),
        UNIQUE(playlist_id, posizione),
        UNIQUE(playlist_id, registrazione_id),
        FOREIGN KEY(cliente_id, registrazione_id) REFERENCES recordings(cliente_id, registrazione_id)
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_zav_pl_cli ON zav_playlists(cliente_id, updated_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_zav_pl_trk ON zav_playlist_tracks(playlist_id, posizione)")
    if conn.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("Violazione dei collegamenti fra cataloghi, soggetti o repertori")
    if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise ValueError("Integrità SQLite non verificata")


def migrate_copy(source, target):
    def build(path):
        dst = sqlite3.connect(path)
        try:
            src = sqlite3.connect(Path(source).resolve().as_uri() + "?mode=ro", uri=True)
            try:
                src.backup(dst)
            finally:
                src.close()
            dst.execute("PRAGMA journal_mode=DELETE")
            dst.execute("BEGIN")
            migrate(dst)
            dst.commit()
        finally:
            dst.close()
    publish_new(target, build)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    args = parser.parse_args()
    migrate_copy(args.source, args.target)
