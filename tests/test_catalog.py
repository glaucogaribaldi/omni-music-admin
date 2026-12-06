from contextlib import closing, redirect_stdout
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import hashlib
import io
import sqlite3
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT / "backend"))
from init_db import init_database
from migrate_catalog import migrate_copy
from import_statement import ingest
from royalty_engine import allocate_eur, Pending

class CatalogChecks(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.stage = Path(self.tmp.name) / "stage.sqlite"
        migrate_copy(ROOT/"data/oma.db",self.stage)
        self.c = sqlite3.connect(self.stage)
        self.addCleanup(self.c.close)
        self.c.execute("PRAGMA foreign_keys=ON")

    def test_snapshot_matches_all_original_fields(self):
        self.c.execute("ATTACH DATABASE ? AS old",(str(ROOT/"data/oma.db"),))
        for (t,) in self.c.execute("SELECT name FROM old.sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
            dest = "legacy_work_share_import" if t == "work_shares" else t
            cols = ",".join(r[1] for r in self.c.execute(f"PRAGMA old.table_info({t})"))
            self.assertEqual(self.c.execute(f"SELECT count(*) FROM old.{t}").fetchone(),
                             self.c.execute(f"SELECT count(*) FROM main.{dest}").fetchone())
            self.assertIsNone(self.c.execute(f"SELECT {cols} FROM old.{t} EXCEPT SELECT {cols} FROM main.{dest}").fetchone(), t)
        self.assertIsNone(self.c.execute("PRAGMA foreign_key_check").fetchone())
        self.assertEqual(self.c.execute("PRAGMA integrity_check").fetchone()[0],"ok")

    def test_cross_client_relationship_rejected(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.c.execute("""INSERT INTO recording_works(cliente_id,registrazione_id,opera_id,ordine,relazione)
              VALUES('C-00001','R-00001','O-00002',2,'Medley')""")

    def test_no_overwrite(self):
        checksum = hashlib.sha256(self.stage.read_bytes()).digest()
        for f in (lambda: init_database(self.stage),lambda: migrate_copy(ROOT/"data/oma.db",self.stage)):
            with self.assertRaises(FileExistsError): f()
        self.assertEqual(checksum,hashlib.sha256(self.stage.read_bytes()).digest())

    def test_fixture(self):
        fixture = self.stage.with_name("new.sqlite")
        with redirect_stdout(io.StringIO()): init_database(fixture)
        with closing(sqlite3.connect(fixture)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM recordings").fetchone()[0],12000)
            self.assertEqual(db.execute("SELECT count(*) FROM recording_works WHERE registrazione_id='R-00100'").fetchone()[0],2)
            self.assertEqual(db.execute("SELECT sum(importo_spettante) FROM royalty_allocations GROUP BY beneficiario ORDER BY beneficiario").fetchall(),[(145,),(55,)])

    def test_remainders_and_negative_lines(self):
        rows=[('r','regola',n,50,'2026-01-01') for n in ('Ada','Bea')]
        for sign in (-1,1):
            self.assertEqual(allocate_eur(Decimal(sign)/100,rows),{'Ada':Decimal(sign)/100,'Bea':0})
        with self.assertRaises(Pending): allocate_eur(1,rows[:1])

    def test_real_import_replay_unknown_and_source(self):
        src=self.stage.with_name('statement.csv')
        src.write_text("isrc,netto_eur\nZZTST2600001,100\nZZTST2600007,100\nZZTST2600005,25\nZZTST2600001,-0.01\n")
        args=(self.stage,src,'CAT-00001','Demo','acct','2026-06')
        batch=ingest(*args)
        self.assertEqual(ingest(*args),batch)
        self.assertEqual(self.c.execute("SELECT sum(net_cents) FROM statement_rows").fetchone()[0],22499)
        self.assertEqual(self.c.execute("SELECT sum(amount_cents) FROM statement_parts").fetchone()[0],19999)
        self.assertEqual(self.c.execute("SELECT netto_ripartibile FROM royalty_lines WHERE import_id=? AND stato='Sospesa'",(batch,)).fetchone(),(25,))
        self.assertEqual(self.c.execute("SELECT content FROM source_statements").fetchone()[0],src.read_bytes())
        with self.assertRaises(ValueError): ingest(*args[:-1],'2026-07')

    def test_invalid_import_rolls_back(self):
        src=self.stage.with_name('broken.csv')
        src.write_text("isrc,netto_eur\nZZTST2600001,1.00\nZZTST2600007,0.001\n")
        with self.assertRaises(ValueError): ingest(self.stage,src,'CAT-00001','Demo','acct','2026-06')
        self.assertEqual(self.c.execute("SELECT count(*) FROM source_statements").fetchone()[0],0)

    def test_sent_payload_requires_matching_admin_decision(self):
        c=self.c
        c.execute("INSERT INTO users VALUES ('u','staging','giacomo',1)")
        c.execute("INSERT INTO media_files(file_id,cliente_id,kind,original_name,byte_size,sha256,revision,state) VALUES ('f','C-00001','CWR','demo.v22',10,?,1,'received')",('f'*64,))
        c.execute("INSERT INTO approval_snapshots(decision_id,cliente_id,action,recipient,payload_sha256,actor_id,decision) VALUES('a','C-00001','CWR','test',?,'u','approve')",('f'*64,))
        sql="INSERT INTO submissions VALUES('s','C-00001','CWR',?,'demo','2.2','f','a','2026-06-01')"
        with self.assertRaises(sqlite3.IntegrityError): c.execute(sql,('altro',))
        c.execute(sql,('test',))
