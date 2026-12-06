import hashlib
import io
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
import uuid
import wave
import zipfile
import xml.etree.ElementTree as ET

from PIL import Image

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"backend"))
from distribution import current, save_release, upload
from ern import build
from media_archive import archive_one
from migrate_catalog import migrate_copy


def jpeg(color="teal"):
    out=io.BytesIO()
    Image.new("RGB",(640,640),color).save(out,"JPEG")
    return out.getvalue()


def wav():
    out=io.BytesIO()
    with wave.open(out,"wb") as w:
        w.setparams((2,2,44100,0,"NONE",""))
        w.writeframes(b"\x00"*44100*4)
    return out.getvalue()


class DistributionTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        path=self.root/"stage.sqlite"
        migrate_copy(ROOT/"data/oma.db",path)
        self.db=sqlite3.connect(path)
        self.addCleanup(self.db.close)
        self.client="C-00001"
        self.album="distribution-demo"
        self.rec=["R-00001","R-00007"]
        self.payload=dict(release_id=self.album,title="Studio Sessions",artist="Studio Band",genre="Jazz",
            label="Test Label",date="2026-12-10",type="Album",barcode="012345678905",expected_version=0,
            tracks=[dict(recording=r,disc=i+1) for i,r in enumerate(self.rec)])
        save_release(self.db,self.client,self.payload)

    def put(self,entity,owner,kind,name,raw):
        return upload(self.db,self.root,entity,owner,self.client,kind,name,io.BytesIO(raw),len(raw))

    def test_artwork_and_retry(self):
        a=self.put("recording",self.rec[0],"artwork","cover.jpeg",jpeg())
        b=self.put("recording",self.rec[0],"artwork","cover.jpeg",jpeg())
        self.assertEqual(a["file_id"],b["file_id"])
        with self.assertRaises(ValueError):
            self.put("release",self.album,"artwork","not-jpeg.jpg",b"1234")
        with self.assertRaises(ValueError):
            self.put("recording","R-00002","artwork","cross.jpg",jpeg())
        self.assertIsNone(current(self.db,"release",self.album,self.client,"artwork"))
        unknown=self.put("recording",self.rec[0],"audio","take.custom",b"opaque audio source")
        self.assertEqual(unknown["properties"]["status"],"Format review required")
        self.assertEqual((self.root/unknown["file_id"]).read_bytes(),b"opaque audio source")

    def test_ern_assets_and_track_order(self):
        self.put("release",self.album,"artwork","album.jpg",jpeg())
        self.put("recording",self.rec[0],"artwork","single.jpg",jpeg("olive"))
        for r in self.rec:
            self.put("recording",r,"audio",r+".wav",wav())
        out=io.BytesIO()
        if not os.environ.get("OMA_ERN_XSD"):
            with self.assertRaisesRegex(ValueError,"Configure the local ERN"):
                build(self.db,self.root,self.client,self.album,dict(sender="PADPIDAOMATEST",recipient="PADPIDADSPTEST",territory="IT",start="2026-12-10"),out)
            return
        build(self.db,self.root,self.client,self.album,dict(sender="PADPIDAOMATEST",recipient="PADPIDADSPTEST",territory="IT",start="2026-12-10"),out)
        with zipfile.ZipFile(out) as z:
            xml=z.read("release.xml")
            root=ET.fromstring(xml)
            self.assertEqual(len(root.findall(".//TrackRelease")),2)
            self.assertEqual([x.text for x in root.findall(".//ResourceGroupContentItem/ReleaseResourceReference")],["A1","A2"])
            self.assertEqual(len(root.findall(".//Image")),2)
            for f in root.findall(".//File"):
                self.assertEqual(hashlib.sha256(z.read(f.findtext("URI"))).hexdigest(),f.findtext("HashSum/HashSumValue"))
            if os.environ.get("OMA_ERN_XSD"):
                from lxml import etree
                schema=etree.XMLSchema(etree.parse(os.environ["OMA_ERN_XSD"]))
                schema.assertValid(etree.fromstring(xml))

    def test_tracklist_rollback(self):
        with self.assertRaises(ValueError):
            save_release(self.db,self.client,dict(self.payload,expected_version=1,tracks=[dict(disc=1,recording="R-00002")]))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM tracklist WHERE uscita_id=?",(self.album,)).fetchone()[0],2)

    def test_archive_requires_remote_hash(self):
        a=self.put("release",self.album,"artwork","album.jpg",jpeg())
        row=(a["file_id"],self.client,"artwork",a["sha256"],a["bytes"])
        class FTP:
            def cwd(self,path): pass
            def storbinary(self,command,stream,blocksize): self.data=stream.read()
            def retrbinary(self,command,write,blocksize): write(self.data if self.good else b"broken")
        ftp=FTP()
        ftp.good=False
        with self.assertRaises(ValueError):
            archive_one(self.db,self.root,row,ftp,"/oma")
        self.assertTrue((self.root/a["file_id"]).exists())
        ftp.good=True
        archive_one(self.db,self.root,row,ftp,"/oma")
        self.assertFalse((self.root/a["file_id"]).exists())
        self.assertEqual(current(self.db,"release",self.album,self.client,"artwork")["archive_state"],"archived")
