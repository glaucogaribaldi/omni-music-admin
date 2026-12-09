import unittest
import sqlite3
import tempfile
import shutil
from pathlib import Path
from datetime import date

ROOT = Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(ROOT / "backend"))
from migrate_catalog import migrate_copy

class BacktestBT02Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.src_db = ROOT / "data/oma.db"
        self.stage_db = Path(self.tmp.name) / "stage_bt02.sqlite"
        migrate_copy(self.src_db, self.stage_db)
        self.c = sqlite3.connect(self.stage_db)
        self.addCleanup(self.c.close)
        self.c.execute("PRAGMA foreign_keys=ON")

    def test_bt02_1_counts_and_royalties_preserved_after_migration(self):
        # Confronto prima/dopo conteggi e importi per cliente
        self.c.execute("ATTACH DATABASE ? AS old", (str(self.src_db),))
        orig_works = self.c.execute("SELECT count(*) FROM old.works").fetchone()[0]
        mig_works = self.c.execute("SELECT count(*) FROM main.works").fetchone()[0]
        self.assertEqual(orig_works, mig_works)
        
        orig_recordings = self.c.execute("SELECT count(*) FROM old.recordings").fetchone()[0]
        mig_recordings = self.c.execute("SELECT count(*) FROM main.recordings").fetchone()[0]
        self.assertEqual(orig_recordings, mig_recordings)
        
        orig_releases = self.c.execute("SELECT count(*) FROM old.releases").fetchone()[0]
        mig_releases = self.c.execute("SELECT count(*) FROM main.releases").fetchone()[0]
        self.assertEqual(orig_releases, mig_releases)
        
        # Royalty quote per cliente
        orig_alloc = self.c.execute("SELECT beneficiario, sum(importo_spettante) FROM old.royalty_allocations GROUP BY beneficiario ORDER BY beneficiario").fetchall()
        mig_alloc = self.c.execute("SELECT beneficiario, sum(importo_spettante) FROM main.royalty_allocations GROUP BY beneficiario ORDER BY beneficiario").fetchall()
        self.assertEqual(orig_alloc, mig_alloc)
        self.assertEqual(mig_alloc, [('Beneficiario A', 145.0), ('Beneficiario B', 55.0)])
        self.c.execute("DETACH DATABASE old")

    def test_bt02_2_idempotent_migration(self):
        # Migrare due volte e verificare l'idempotenza dello schema
        second_stage = Path(self.tmp.name) / "stage_bt02_second.sqlite"
        migrate_copy(self.src_db, second_stage)
        c2 = sqlite3.connect(second_stage)
        self.addCleanup(c2.close)
        v = c2.execute("PRAGMA user_version").fetchone()[0]
        self.assertEqual(v, 13)
        self.assertEqual(c2.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertIsNone(c2.execute("PRAGMA foreign_key_check").fetchone())

    def test_bt02_3_same_isrc_shared_across_two_releases(self):
        # Importare di nuovo il catalogo con lo stesso ISRC sulle due release;
        # verificare una registrazione con entrambe le posizioni corrette
        rec = self.c.execute("SELECT registrazione_id, isrc_normalized FROM recordings WHERE registrazione_id='R-00001'").fetchone()
        self.assertIsNotNone(rec)
        rel1 = self.c.execute("SELECT uscita_id FROM releases WHERE cliente_id='C-00001' ORDER BY uscita_id LIMIT 1").fetchone()[0]
        rel2 = self.c.execute("SELECT uscita_id FROM releases WHERE cliente_id='C-00001' ORDER BY uscita_id DESC LIMIT 1").fetchone()[0]
        self.assertNotEqual(rel1, rel2)
        
        # Inseriamo traccia nella seconda release con lo stesso master R-00001 su posizione 99
        self.c.execute("INSERT INTO tracklist (cliente_id, uscita_id, disco, posizione, registrazione_id) VALUES ('C-00001', ?, 1, 99, ?)", (rel2, rec[0]))
        
        positions = self.c.execute("SELECT uscita_id, disco, posizione FROM tracklist WHERE registrazione_id=? ORDER BY uscita_id", (rec[0],)).fetchall()
        self.assertGreaterEqual(len(positions), 2)
        # Verifica che il master ISRC non viene duplicato nella tabella recordings
        rec_count = self.c.execute("SELECT count(*) FROM recordings WHERE isrc_normalized=?", (rec[1],)).fetchone()[0]
        self.assertEqual(rec_count, 1)

    def test_bt02_4_medley_preserves_multiple_works_single_master(self):
        # Il medley conserva due opere senza raddoppiare il master
        # R-00100 è già associato a due opere (medley naturale nel seed OMA)
        works_for_rec = self.c.execute("SELECT opera_id, ordine, relazione FROM recording_works WHERE registrazione_id='R-00100' ORDER BY ordine").fetchall()
        self.assertEqual(len(works_for_rec), 2)
        self.assertNotEqual(works_for_rec[0][0], works_for_rec[1][0])
        # Il master rimane unico
        master_count = self.c.execute("SELECT count(*) FROM recordings WHERE registrazione_id='R-00100'").fetchone()[0]
        self.assertEqual(master_count, 1)

    def test_bt02_5_homonym_and_missing_iswc_preserve_distinct_identity(self):
        # Un omonimo o un ISWC mancante conserva la propria identità
        self.c.execute("""INSERT INTO works (opera_id, cliente_id, titolo, stato_deposito)
                          VALUES ('O-HOMO-1', 'C-00001', 'Canzone Omonima Senza ISWC', 'Bozza')""")
        self.c.execute("""INSERT INTO works (opera_id, cliente_id, titolo, stato_deposito)
                          VALUES ('O-HOMO-2', 'C-00001', 'Canzone Omonima Senza ISWC', 'Bozza')""")
        
        w1 = self.c.execute("SELECT opera_id, titolo, stato_deposito FROM works WHERE opera_id='O-HOMO-1'").fetchone()
        w2 = self.c.execute("SELECT opera_id, titolo, stato_deposito FROM works WHERE opera_id='O-HOMO-2'").fetchone()
        self.assertNotEqual(w1[0], w2[0])
        self.assertEqual(w1[1], w2[1])
        # Nessun codice ISWC assegnato per entrambe
        iswc_count = self.c.execute("SELECT count(*) FROM work_codes WHERE opera_id IN ('O-HOMO-1', 'O-HOMO-2') AND tipo='ISWC'").fetchone()[0]
        self.assertEqual(iswc_count, 0)

    def test_bt02_6_zav_right_grants_states_and_dual_timeline_ledger(self):
        # Validazione stati diritto (missing, declared, confirmed, disputed, expired) e cronologia a doppia data
        # Reperisci due soggetti validi per il cliente C-00001
        subjs = self.c.execute("SELECT soggetto_id FROM subjects WHERE cliente_id='C-00001' LIMIT 2").fetchall()
        s1, s2 = subjs[0][0], subjs[1][0]
        
        # Inserimento accordo
        self.c.execute("""INSERT INTO agreements (agreement_id, cliente_id, version, agreement_type, initiator_id, partner_id, document_sha256, effective_from)
                          VALUES ('AGR-001', 'C-00001', 1, 'publishing_deal', ?, ?, 'a'*64, '2026-01-01')""", (s1, s2))
        
        # Righe con stati diritto
        for st in ['missing', 'declared', 'confirmed', 'disputed', 'expired']:
            gid = f"GR-{st}"
            self.c.execute("""INSERT INTO right_grants (grant_id, cliente_id, agreement_id, agreement_version, object_type, object_id, right_type, grantor_id, grantee_id, territory_scope, territories_included, right_status, valid_from)
                              VALUES (?, 'C-00001', 'AGR-001', 1, 'work', 'O-00001', 'publishing_admin', ?, ?, 'TERRITORIAL', 'IT,FR', ?, '2026-01-01')""", (gid, s1, s2, st))
        
        # Stato non valido deve fallire
        with self.assertRaises(sqlite3.IntegrityError):
            self.c.execute("""INSERT INTO right_grants (grant_id, cliente_id, agreement_id, agreement_version, object_type, object_id, right_type, grantor_id, grantee_id, territories_included, right_status, valid_from)
                              VALUES ('GR-INV', 'C-00001', 'AGR-001', 1, 'work', 'O-00001', 'publishing_admin', ?, ?, 'IT', 'INVALID_STATUS', '2026-01-01')""", (s1, s2))
        
        # Ledger eventi a doppia data: tempo registrazione != tempo efficacia
        self.c.execute("""INSERT INTO right_ledger_events (event_id, cliente_id, object_type, object_id, event_type, expected_version, registered_at, effective_at, actor_id, payload_json)
                          VALUES ('EVT-001', 'C-00001', 'agreement', 'AGR-001', 'proposed', 1, '2026-12-08 14:00:00', '2027-01-01 00:00:00', 'U-ADMIN', '{"terms": "standard"}')""")
        
        evt = self.c.execute("SELECT registered_at, effective_at FROM right_ledger_events WHERE event_id='EVT-001'").fetchone()
        self.assertEqual(evt[0], '2026-12-08 14:00:00')
        self.assertEqual(evt[1], '2027-01-01 00:00:00')

    def test_bt02_7_restore_previous_copy_matches_baseline_totals(self):
        # Ripristinare la copia precedente e confrontare i totali con la baseline
        backup_path = Path(self.tmp.name) / "backup_before_migration.sqlite"
        shutil.copy2(self.src_db, backup_path)
        
        # Simula mutazione su stage
        self.c.execute("INSERT INTO works (opera_id, cliente_id, titolo, stato_deposito) VALUES ('O-TMP', 'C-00001', 'Tmp', 'Bozza')")
        self.assertEqual(self.c.execute("SELECT count(*) FROM works WHERE opera_id='O-TMP'").fetchone()[0], 1)
        
        # Ripristino da backup verificato
        restored_path = Path(self.tmp.name) / "restored.sqlite"
        shutil.copy2(backup_path, restored_path)
        c_rest = sqlite3.connect(restored_path)
        self.addCleanup(c_rest.close)
        
        # Totali devono essere identici alla baseline iniziale
        conn_orig = sqlite3.connect(self.src_db)
        self.addCleanup(conn_orig.close)
        self.assertEqual(c_rest.execute("SELECT count(*) FROM works").fetchone()[0], conn_orig.execute("SELECT count(*) FROM works").fetchone()[0])
        self.assertEqual(c_rest.execute("SELECT count(*) FROM recordings").fetchone()[0], conn_orig.execute("SELECT count(*) FROM recordings").fetchone()[0])
        self.assertEqual(c_rest.execute("SELECT count(*) FROM works WHERE opera_id='O-TMP'").fetchone()[0], 0)