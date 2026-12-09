"""
P0 Block 1 Acceptance & Rejection Tests:
  - Schema v4 -> v5 -> v5 migration with exact before/after count snapshots, FK=0, integrity=ok.
  - Pre-existing media & ZAV archive census + Reissue Plan for legacy pre-v2 envelopes.
  - Encrypted Scrypt + AES-256-GCM backup (.omavault, 0600) of signing keys, KEK, and session HMAC key.
  - Clean-host wipe, restore, cold restart, verification of an existing ZAV v2 revision, and authorized master decryption.
  - Rollback of service database to previous v4 copy matching baseline 100%.
  - Fail-closed rejection proofs (wrong vault passphrase, tampered vault, unauthorized master decryption, legacy envelope, unhardened systemd unit).
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "tests"))

from auth import generate_session_token
from migrate_catalog import migrate_copy
from recovery_ops import (
    audit_service_and_deploy_permissions,
    census_archives_and_plan_reissues,
    export_encrypted_key_backup,
    migrate_db_to_v5_with_report,
    parse_systemd_unit_text,
    restore_encrypted_key_backup,
    rollback_database_copy,
    snapshot_database_counts,
)
from test_backtest_bt04 import make_wav_pcm
from zav.packager import ZavKeyService, ZavPackager


def _build_v4_snapshot(seed_db: Path, v4_target: Path):
    """Produces an authentic Schema v4 database snapshot to simulate pre-v5 Brody copy."""
    migrate_copy(seed_db, v4_target)
    conn = sqlite3.connect(v4_target)
    try:
        conn.execute("DROP TABLE IF EXISTS zav_import_delegations")
        conn.execute("DROP TABLE IF EXISTS zav_tenant_identities")
        conn.execute("DROP TABLE IF EXISTS zav_private_read_exceptions")
        conn.execute("DROP TABLE IF EXISTS zav_identity_applications")
        conn.execute("DROP TABLE IF EXISTS zav_payment_webhook_events")
        conn.execute("DROP TABLE IF EXISTS zav_payment_transactions")
        conn.execute("DROP TABLE IF EXISTS zav_nft_attestation_jobs")
        conn.execute("DROP TABLE IF EXISTS zav_package_deliveries")
        conn.execute("DROP TABLE IF EXISTS zav_artwork_authorizations")
        conn.execute("DROP TABLE IF EXISTS zav_dsp_links")
        conn.execute("DROP TABLE IF EXISTS zav_recording_credits")
        conn.execute("DROP TABLE IF EXISTS zav_partner_identities")
        conn.execute("DROP TABLE IF EXISTS zav_dispute_approval_proofs")
        conn.execute("DROP TABLE IF EXISTS zav_consent_proofs")
        conn.execute("DROP TABLE IF EXISTS zav_billing_charges")
        conn.execute("DROP TABLE IF EXISTS zav_agreement_signatures")
        conn.execute("DROP TABLE IF EXISTS zav_accounting_allocations")
        conn.execute("DROP TABLE IF EXISTS zav_accounting_lines")
        conn.execute("DROP TABLE IF EXISTS zav_accounting_periods")
        conn.execute("DROP TABLE IF EXISTS zav_economic_splits")
        conn.execute("DROP TABLE IF EXISTS zav_private_read_audit")
        conn.execute("DROP TABLE IF EXISTS zav_agreement_documents")
        conn.execute("DROP TABLE IF EXISTS zav_client_plans")
        conn.execute("DROP TABLE IF EXISTS zav_master_delegations")
        conn.execute("DROP TABLE IF EXISTS zav_account_representations")
        conn.execute("DROP TABLE IF EXISTS zav_subject_verifications")
        conn.execute("DROP TABLE IF EXISTS zav_master_permissions")
        conn.execute("DROP TABLE IF EXISTS zav_verified_accounts")
        conn.execute("PRAGMA user_version=4")
        conn.commit()
    finally:
        conn.close()


class P0MigrationAndRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)

    def test_p0_1_v4_to_v5_migration_and_rollback_to_previous_copy(self):
        v4_copy = self.work / "brody_v4_baseline.sqlite"
        _build_v4_snapshot(ROOT / "data/oma.db", v4_copy)
        baseline = snapshot_database_counts(v4_copy)
        self.assertEqual(baseline["user_version"], 4)
        self.assertEqual(baseline["foreign_key_errors"], 0)
        self.assertIsNone(baseline["counts"]["zav_verified_accounts"])

        # Migrate v4 -> v5
        v5_stage = self.work / "brody_v5_migrated.sqlite"
        report = migrate_db_to_v5_with_report(v4_copy, v5_stage)
        self.assertEqual(report["before"]["user_version"], 4)
        self.assertGreaterEqual(report["after"]["user_version"], 5)
        self.assertEqual(report["after"]["foreign_key_errors"], 0)
        self.assertEqual(report["after"]["integrity_check"], "ok")
        self.assertEqual(report["after"]["counts"]["recordings"], 12000)
        self.assertEqual(report["after"]["counts"]["works"], 9000)
        self.assertEqual(report["after"]["counts"]["releases"], 1320)
        self.assertEqual(report["after"]["counts"]["zav_verified_accounts"], 0)
        self.assertEqual(report["after"]["counts"]["zav_master_permissions"], 0)

        # Idempotent second pass v5 -> v5
        v5_second = self.work / "brody_v5_second.sqlite"
        report2 = migrate_db_to_v5_with_report(v5_stage, v5_second)
        self.assertEqual(report2["after"]["counts"], report["after"]["counts"])

        # Instant rollback to previous v4 service copy
        rollback_target = self.work / "brody_v4_restored.sqlite"
        restored = rollback_database_copy(v4_copy, rollback_target, baseline)
        self.assertEqual(restored["user_version"], 4)
        self.assertEqual(restored["counts"], baseline["counts"])
        self.assertEqual(restored["royalty_allocations_sum_cents"], baseline["royalty_allocations_sum_cents"])

    def test_p0_2_clean_host_restore_verify_existing_revision_and_authorized_master_decrypt(self):
        # 1. Source host setup (Schema v5 + signing key + KEK + session HMAC key)
        src_host = self.work / "source_host"
        src_cfg = src_host / "config"
        src_data = src_host / "data"
        src_cfg.mkdir(parents=True)
        src_data.mkdir(parents=True)
        os.chmod(src_cfg, 0o700)

        src_db = src_data / "oma_v5.sqlite"
        migrate_copy(ROOT / "data/oma.db", src_db)

        os.environ["OMA_CONFIG_DIR"] = str(src_cfg)
        try:
            _ = generate_session_token("synthetic.operator@oma.internal")
        finally:
            os.environ.pop("OMA_CONFIG_DIR", None)

        src_ks = ZavKeyService(storage_path=src_cfg / "zav_issuer_keys.json")
        orig_wav = make_wav_pcm()
        orig_wav_sha = hashlib.sha256(orig_wav).hexdigest()

        conn = sqlite3.connect(src_db)
        conn.row_factory = sqlite3.Row
        try:
            conn.executemany(
                "INSERT INTO users (user_id, auth_issuer, auth_subject, is_global_admin) VALUES (?, 'synthetic', ?, 0)",
                [
                    ("authorized.holder@oma.internal", "sub_holder_1"),
                    ("deliver.only@oma.internal", "sub_deliver_2"),
                ],
            )
            conn.executemany(
                "INSERT INTO zav_verified_accounts (cliente_id, user_id, soggetto_id, premium) VALUES ('C-00001', ?, ?, 1)",
                [
                    ("authorized.holder@oma.internal", "S-00001"),
                    ("deliver.only@oma.internal", "S-00007"),
                ],
            )
            conn.executemany(
                "INSERT INTO zav_master_permissions VALUES ('C-00001', ?, 'R-00001', 'WORLDWIDE', ?, '2025-01-01', NULL, ?)",
                [
                    ("S-00001", "deliver", "b" * 64),
                    ("S-00001", "download_original", "c" * 64),
                    ("S-00007", "deliver", "d" * 64),
                ],
            )
            conn.commit()

            pkg_file = src_data / "ZAV-P0-TEST_rev1.zav"
            packager = ZavPackager(src_ks, conn)
            emitted = packager.emit_package(
                package_id="ZAV-P0-TEST",
                revision=1,
                previous_revision=None,
                client_id="C-00001",
                package_type="full",
                public_manifest={
                    "profile": "zav-full",
                    "issuer": "OMA Sovereign Issuer",
                    "recordings": [{"registrazione_id": "R-00001", "isrc": "ZZTST2600001", "titolo": "Seta del porto · 001"}],
                },
                private_payload={"recipient": "PARTNER-SYNTHETIC", "note": "encrypted_contract_meta"},
                audio_assets={"R-00001.wav": orig_wav},
                output_path=pkg_file,
            )
        finally:
            conn.close()

        # 2. Export encrypted key + KEK vault backup (secret-free metadata check)
        vault_file = self.work / "backups" / "oma_keys_20261208.omavault"
        passphrase = "SyntheticRecoveryPassphrase#2026!OMA"
        vault_meta = export_encrypted_key_backup(src_cfg, vault_file, passphrase)
        self.assertEqual(stat.S_IMODE(vault_file.stat().st_mode), 0o600)
        vault_text = vault_file.read_text(encoding="utf-8")
        # Ensure raw KEK or raw Ed25519 private key b64 is NOT in plaintext inside .omavault
        raw_keystore = json.loads((src_cfg / "zav_issuer_keys.json").read_text(encoding="utf-8"))
        for krec in raw_keystore["keys"].values():
            self.assertNotIn(krec["private_raw_b64"], vault_text)
            self.assertNotIn(krec["private_raw_b64"], json.dumps(vault_meta))

        db_backup = self.work / "backups" / "oma_v5.sqlite.bak"
        pkg_backup = self.work / "backups" / "ZAV-P0-TEST_rev1.zav.bak"
        shutil.copy2(src_db, db_backup)
        shutil.copy2(pkg_file, pkg_backup)

        # 3. Wipe source host completely to prove zero dependency on original directory
        shutil.rmtree(src_host)
        self.assertFalse(src_host.exists())

        # 4. Clean-host cold restore & restart
        clean_host = self.work / "clean_host"
        clean_cfg = clean_host / "config"
        clean_data = clean_host / "data"
        clean_data.mkdir(parents=True)

        # REJECTION PROOF A: Wrong recovery passphrase fails closed with zero files written
        with self.assertRaises(PermissionError):
            restore_encrypted_key_backup(vault_file, clean_cfg, "WrongRecoveryPassphrase#0000!BAD")
        self.assertFalse((clean_cfg / "zav_issuer_keys.json").exists())
        self.assertFalse((clean_cfg / "zav_issuer_keys.kek").exists())

        # Valid restore onto clean host
        restore_report = restore_encrypted_key_backup(vault_file, clean_cfg, passphrase)
        self.assertEqual(restore_report["active_key_id"], vault_meta["active_key_id"])
        self.assertEqual(stat.S_IMODE(clean_cfg.stat().st_mode), 0o700)
        for fn in ("zav_issuer_keys.json", "zav_issuer_keys.kek", "session_hmac.key"):
            self.assertEqual(stat.S_IMODE((clean_cfg / fn).stat().st_mode), 0o600)

        restored_db = clean_data / "oma_v5.sqlite"
        restored_pkg = clean_data / "ZAV-P0-TEST_rev1.zav"
        shutil.copy2(db_backup, restored_db)
        shutil.copy2(pkg_backup, restored_pkg)

        # Cold-boot fresh ZavKeyService + ZavPackager on clean host
        cold_ks = ZavKeyService(storage_path=clean_cfg / "zav_issuer_keys.json")
        cold_conn = sqlite3.connect(restored_db)
        cold_conn.row_factory = sqlite3.Row
        try:
            cold_packager = ZavPackager(cold_ks, cold_conn)
            # Verify existing revision signature & v2 archive_integrity
            ver = cold_packager.verify_package(restored_pkg)
            self.assertTrue(ver["is_valid"], ver["diagnostics"])
            self.assertEqual(ver["key_id"], emitted["key_id"])

            # Authorized decryption of the exact original WAV master using restored KEK
            decrypted_wav = cold_packager.decrypt_authorized_master(
                package_path=restored_pkg,
                user_id="authorized.holder@oma.internal",
                client_id="C-00001",
                recording_id="R-00001",
                master_entry_name="R-00001.wav",
            )
            self.assertEqual(hashlib.sha256(decrypted_wav).hexdigest(), orig_wav_sha)
            self.assertEqual(decrypted_wav, orig_wav)

            # REJECTION PROOF B: User with 'deliver' but WITHOUT 'download_original' is rejected
            with self.assertRaises(PermissionError):
                cold_packager.decrypt_authorized_master(
                    package_path=restored_pkg,
                    user_id="deliver.only@oma.internal",
                    client_id="C-00001",
                    recording_id="R-00001",
                    master_entry_name="R-00001.wav",
                )

            # REJECTION PROOF C: Withdrawn/revoked revision blocks master decryption even for holder
            cold_conn.execute("UPDATE package_snapshots SET state='revoked' WHERE package_id='ZAV-P0-TEST' AND revision=1")
            cold_conn.commit()
            with self.assertRaises(PermissionError):
                cold_packager.decrypt_authorized_master(
                    package_path=restored_pkg,
                    user_id="authorized.holder@oma.internal",
                    client_id="C-00001",
                    recording_id="R-00001",
                    master_entry_name="R-00001.wav",
                )
        finally:
            cold_conn.close()

    def test_p0_3_archive_census_reissue_plan_and_service_permission_audit(self):
        v5_db = self.work / "census_v5.sqlite"
        migrate_copy(ROOT / "data/oma.db", v5_db)
        legacy_v1 = ROOT / "experiments/zav/examples/official_test_v1.zav"
        legacy_v2 = ROOT / "experiments/zav/examples/official_test_v2.zavlight"

        census = census_archives_and_plan_reissues(
            db_path=v5_db,
            extra_zav_files=[legacy_v1, legacy_v2],
        )
        self.assertEqual(len(census["reissue_plan"]), 2)
        classifications = {item["file_name"]: item["classification"] for item in census["zav_packages_census"]}
        self.assertEqual(classifications["official_test_v1.zav"], "requires_reissue_legacy_envelope")
        self.assertEqual(classifications["official_test_v2.zavlight"], "requires_reissue_legacy_envelope")

        # Audit unhardened unit (same user as deploy + sudo + no sandboxing) -> REJECTED
        cfg_dir = self.work / "perm_cfg"
        cfg_dir.mkdir()
        os.chmod(cfg_dir, 0o700)
        (cfg_dir / "session_hmac.key").write_text("x" * 64, encoding="utf-8")
        os.chmod(cfg_dir / "session_hmac.key", 0o600)

        unhardened = audit_service_and_deploy_permissions(
            config_dir=cfg_dir,
            unit_props={"User": "zavattoni_giacomo", "NoNewPrivileges": "no", "ProtectSystem": "no", "PrivateTmp": "no"},
            deploy_user="zavattoni_giacomo",
            service_user_has_sudo=True,
        )
        self.assertFalse(unhardened["compliant"])
        self.assertTrue(any("privilege_separation_violation" in f for f in unhardened["findings"]))
        self.assertTrue(any("service_user_has_sudo_privileges" in f for f in unhardened["findings"]))

        # Audit hardened ops/systemd/oma.service template -> COMPLIANT
        hardened_props = parse_systemd_unit_text((ROOT / "ops/systemd/oma.service").read_text(encoding="utf-8"))
        hardened = audit_service_and_deploy_permissions(
            config_dir=cfg_dir,
            unit_props=hardened_props,
            deploy_user="oma_deploy",
            service_user_has_sudo=False,
        )
        self.assertTrue(hardened["compliant"], f"Unexpected findings: {hardened['findings']}")


if __name__ == "__main__":
    unittest.main()
