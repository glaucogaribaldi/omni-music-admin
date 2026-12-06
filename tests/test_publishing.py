import sqlite3
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"backend"))
from cwr_sync import flush_one
from migrate_catalog import migrate_copy
from publishing import save_work, add_recording


class PublishingTests(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        stage=Path(temp.name)/"stage.db"
        migrate_copy(ROOT/"data/oma.db",stage)
        self.db=sqlite3.connect(stage)
        self.addCleanup(self.db.close)
        self.client="C-00001"
        self.share=dict(party_id="S-00001",role="C",basis="ownership",pr=1667,mr=5000)
        self.work="TEST-WORK"

    def save(self,version,parties):
        return save_work(self.db,self.client,self.work,"A new work",None,version,parties)

    def test_import_preserves_unknown_rights_and_source(self):
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM cwr_interests WHERE pr=5000 AND sr IS NULL").fetchone()[0],18000)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM legacy_work_share_import").fetchone()[0],18000)

    def test_two_destinations_retry_and_edit(self):
        self.save(0,[self.share,dict(self.share,party_id='S-00007')])
        calls={}
        def publisher(sheet,rows,previous):
            calls.setdefault(sheet,{}).update(rows)
        def unavailable(*args):
            raise OSError("Temporary failure")
        def flush(scope,send):
            flush_one(self.db,scope,scope,self.client,self.work,send)
        flush("master",publisher)
        with self.assertRaises(OSError):
            flush("client",unavailable)
        self.assertEqual(self.db.execute("SELECT applied_version FROM cwr_replica_queue WHERE work_id=? ORDER BY scope",(self.work,)).fetchall(),[(0,),(1,)])
        flush("client",publisher)
        self.assertEqual(calls["master"],calls["client"])
        self.assertEqual(calls["client"][2][11:14],["01667","05000",""])
        self.save(1,[self.share])
        flush("client",publisher)
        self.assertEqual(calls["client"][2][4],2)
        self.assertTrue(all(v=="" for v in calls["client"][3]))
        with self.assertRaises(ValueError):
            self.save(1,[self.share])

    def test_wrong_party_rolls_back_both_registers(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.save(0,[dict(self.share,party_id='S-00002')])
        self.assertIsNone(self.db.execute("SELECT work_id FROM cwr_replica_queue WHERE work_id=?",(self.work,)).fetchone())
        with self.assertRaises(ValueError):
            self.save(0,[dict(self.share,pr=16.67)])

    def test_new_recording_and_cover_queue_same_work(self):
        import uuid
        track=dict(recording_id=str(uuid.uuid4()),title="One work",isrc="ZZTST2699911",
                   duration=221,catalog_id="CAT-00001",artist_id="S-00001",work_ids=[])
        created=add_recording(self.db,self.client,track)
        cover=dict(track,recording_id=str(uuid.uuid4()),isrc="ZZTST2699912",work_ids=created["work_ids"])
        add_recording(self.db,self.client,cover)
        from cwr_sync import snapshot
        row=snapshot(self.db,self.client,created["work_ids"][0])[0]
        self.assertEqual(row[14],"ZZTST2699911, ZZTST2699912")
        self.assertEqual(self.db.execute("SELECT version FROM cwr_replica_queue WHERE work_id=?",created["work_ids"]).fetchall(),[(3,),(3,)])
