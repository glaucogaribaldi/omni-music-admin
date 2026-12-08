import unittest
import sqlite3
import tempfile
import hashlib
import json
from pathlib import Path
import sys
import os

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "experiments/zav"))

from migrate_catalog import migrate_copy
from packager import ZavKeyService, ZavPackager, inspect_and_validate_audio

def make_wav_pcm(bits=16, channels=2, sample_rate=44100, duration_samples=4410):
    import struct
    bytes_per_sample = bits // 8
    block_align = channels * bytes_per_sample
    avg_bytes_sec = sample_rate * block_align
    data_size = duration_samples * block_align
    fmt_chunk = struct.pack("<4sIHHIIHH", b"fmt ", 16, 1, channels, sample_rate, avg_bytes_sec, block_align, bits)
    data_chunk = struct.pack("<4sI", b"data", data_size) + (b"\x55" * data_size)
    riff_size = 4 + len(fmt_chunk) + len(data_chunk)
    riff_chunk = struct.pack("<4sI4s", b"RIFF", riff_size, b"WAVE")
    return riff_chunk + fmt_chunk + data_chunk

def make_wav_float(channels=2, sample_rate=44100, duration_samples=4410):
    import struct
    bits = 32
    bytes_per_sample = 4
    block_align = channels * bytes_per_sample
    avg_bytes_sec = sample_rate * block_align
    data_size = duration_samples * block_align
    fmt_chunk = struct.pack("<4sIHHIIHH", b"fmt ", 16, 3, channels, sample_rate, avg_bytes_sec, block_align, bits)
    data_chunk = struct.pack("<4sI", b"data", data_size) + (b"\xaa" * data_size)
    riff_size = 4 + len(fmt_chunk) + len(data_chunk)
    riff_chunk = struct.pack("<4sI4s", b"RIFF", riff_size, b"WAVE")
    return riff_chunk + fmt_chunk + data_chunk

def make_flac_header(channels=2, sample_rate=44100, bits=16):
    import struct
    magic = b"fLaC"
    block_header = struct.pack(">I", 34)
    val = (sample_rate << 44) | ((channels - 1) << 41) | ((bits - 1) << 36) | 44100
    b_val = struct.pack(">Q", val)
    streaminfo = struct.pack(">HH3s3s", 4096, 4096, b"\x00\x00\x00", b"\x00\x00\x00") + b_val + (b"\x00" * 16)
    return magic + block_header + streaminfo

class BacktestBT04Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "stage_bt04.sqlite"
        migrate_copy(ROOT / "data/oma.db", self.db_path)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        self.conn.execute("PRAGMA foreign_keys=ON")
        
        self.keys = ZavKeyService()
        self.packager = ZavPackager(self.keys, self.conn)
        self.client_id = "C-00001"
        self.package_id = "PKG-TEST-001"
        
        self.public_manifest = {
            "profile": "zav-test/1",
            "package_id": self.package_id,
            "revision": 1,
            "title": "ZAV Test Anthology",
            "releases": [{"id": "U-00001", "title": "Release 1", "upc": "012345678905"}],
            "works": [{"id": "O-00001", "title": "Opera Test 1"}],
            "recordings": [{"id": "R-00001", "isrc": "ZZTST2600001", "title": "Track 1"}]
        }
        self.private_payload = {
            "mandates": [{"id": "M1", "partner": "S-00002", "territories": ["IT", "FR"]}],
            "contracts": [{"id": "CTR-01", "terms": "standard_split"}]
        }
        
        # Audio assets
        self.audio_wav16 = make_wav_pcm(16)
        self.audio_wav24 = make_wav_pcm(24)
        self.audio_wav32 = make_wav_pcm(32)
        self.audio_float = make_wav_float()
        self.audio_flac = make_flac_header(2, 44100, 16)
        
        self.audio_assets = {
            "track_16bit.wav": self.audio_wav16,
            "track_24bit.wav": self.audio_wav24,
            "track_32bit.wav": self.audio_wav32,
            "track_float.wav": self.audio_float,
            "track_hi_res.flac": self.audio_flac
        }
    
    def test_bt04_1_audio_assets_round_trip_and_formats(self):
        # 1. Round-trip byte per byte degli originali; più file audio e più registrazioni
        for fname, raw in self.audio_assets.items():
            info = inspect_and_validate_audio(raw, fname)
            self.assertTrue(info["is_valid"], f"Audio inspection failed for {fname}: {info['diagnostics']}")
        
        # Emit full package
        full_pkg_path = self.root / "test_full.zav"
        meta = self.packager.emit_package(
            package_id=self.package_id,
            revision=1,
            previous_revision=None,
            client_id=self.client_id,
            package_type="full",
            public_manifest=self.public_manifest,
            private_payload=self.private_payload,
            audio_assets=self.audio_assets,
            output_path=full_pkg_path
        )
        self.assertTrue(full_pkg_path.exists())
        
        # Extract and verify exact byte-for-byte fidelity
        from zipfile import ZipFile
        with ZipFile(full_pkg_path, "r") as z:
            for fname, original_bytes in self.audio_assets.items():
                wrapped = z.read("private/wrapped-key.bin")
                key = self.keys.decrypt_private_payload(self.keys._wrapping_key, wrapped[:12], wrapped[12:])
                encrypted = z.read(f"masters/{fname}.enc")
                self.assertNotIn(f"masters/{fname}", z.namelist())
                extracted = self.keys.decrypt_private_payload(key, encrypted[:12], encrypted[12:])
                self.assertEqual(len(extracted), len(original_bytes))
                self.assertEqual(hashlib.sha256(extracted).hexdigest(), hashlib.sha256(original_bytes).hexdigest())
    
    def test_bt04_2_tampered_manifest_fails_verification(self):
        # 2. Alterare una copia sintetica del manifesto o file: verifica fallita
        full_pkg_path = self.root / "test_tamper.zav"
        self.packager.emit_package(
            package_id="PKG-TAMPER", revision=1, previous_revision=None,
            client_id=self.client_id, package_type="full",
            public_manifest=self.public_manifest, private_payload=self.private_payload,
            audio_assets=self.audio_assets, output_path=full_pkg_path
        )
        
        # Verify pristine first
        v_clean = self.packager.verify_package(full_pkg_path)
        self.assertTrue(v_clean["is_valid"])
        
        # Tamper manifest in archive
        tampered_pkg_path = self.root / "test_tampered_manifest.zav"
        from zipfile import ZipFile, ZIP_STORED
        with ZipFile(full_pkg_path, "r") as z_in, ZipFile(tampered_pkg_path, "w", ZIP_STORED) as z_out:
            for item in z_in.infolist():
                b = z_in.read(item.filename)
                if item.filename == "manifest.json":
                    b = b.replace(b"Release 1", b"Tampered Title")
                z_out.writestr(item, b)
        
        v_tampered = self.packager.verify_package(tampered_pkg_path)
        self.assertFalse(v_tampered["is_valid"])
        self.assertIn("Signature verification failed", v_tampered["diagnostics"])
    
    def test_bt04_3_key_revocation_invalidates_signatures(self):
        # 3. Revocare una chiave di test e controllare il comportamento di vecchie revisioni
        kid = self.keys._active_key_id
        pkg_path = self.root / "test_revoke.zav"
        self.packager.emit_package(
            package_id="PKG-REV", revision=1, previous_revision=None,
            client_id=self.client_id, package_type="full",
            public_manifest=self.public_manifest, private_payload=self.private_payload,
            audio_assets={"track_16.wav": self.audio_wav16}, output_path=pkg_path, key_id=kid
        )
        
        # Prior to revocation: valid
        self.assertTrue(self.packager.verify_package(pkg_path)["is_valid"])
        
        # Revoke the key
        self.keys.revoke_key(kid, reason="emergency_security_test")
        
        # After revocation: verification fails
        v_rev = self.packager.verify_package(pkg_path)
        self.assertFalse(v_rev["is_valid"])
        self.assertIn("REVOKED", v_rev["diagnostics"])
    
    def test_bt04_4_concurrency_and_retry_idempotency(self):
        # 4. Simulare arresto tra generazione e pubblicazione, retry e due emissioni concorrenti:
        # una sola revisione corrente, nessuna emissione parziale
        pkg_path1 = self.root / "test_conc_1.zav"
        pkg_path2 = self.root / "test_conc_2.zav"
        
        # Prima emissione ha successo
        res1 = self.packager.emit_package(
            package_id="PKG-CONC", revision=1, previous_revision=None,
            client_id=self.client_id, package_type="light",
            public_manifest=self.public_manifest, private_payload=self.private_payload,
            audio_assets={}, output_path=pkg_path1
        )
        self.assertEqual(res1["revision"], 1)
        
        # Seconda emissione concorrente sulla stessa revisione deve fallire (idempotenza / lock optimistico)
        with self.assertRaises(RuntimeError) as ctx:
            self.packager.emit_package(
                package_id="PKG-CONC", revision=1, previous_revision=None,
                client_id=self.client_id, package_type="light",
                public_manifest=self.public_manifest, private_payload=self.private_payload,
                audio_assets={}, output_path=pkg_path2
            )
        self.assertIn("already emitted", str(ctx.exception))
        
        # Verifica che a DB esiste esattamente una sola riga
        count = self.conn.execute("SELECT count(*) FROM package_snapshots WHERE package_id='PKG-CONC' AND revision=1").fetchone()[0]
        self.assertEqual(count, 1)
    
    def test_bt04_5_measure_full_light_and_mandate_delta_zero_master_bytes(self):
        # 5. Misurare byte di completo, leggero e delta di solo mandato;
        # in quest'ultimo devono transitare zero byte di master
        full_path = self.root / "release_v1_full.zav"
        light_path = self.root / "release_v1_light.zavlight"
        delta_path = self.root / "release_v2_mandate.zavdelta"
        
        res_full = self.packager.emit_package(
            package_id="PKG-SIZES", revision=1, previous_revision=None,
            client_id=self.client_id, package_type="full",
            public_manifest=self.public_manifest, private_payload=self.private_payload,
            audio_assets=self.audio_assets, output_path=full_path
        )
        
        res_light = self.packager.emit_package(
            package_id="PKG-SIZES", revision=2, previous_revision=1,
            client_id=self.client_id, package_type="light",
            public_manifest=self.public_manifest, private_payload=self.private_payload,
            audio_assets=self.audio_assets, output_path=light_path
        )
        
        # Mandate Delta with updated territorial grants (zero audio assets)
        delta_manifest = dict(self.public_manifest, revision=3)
        delta_private = {"updated_mandate": "FR_territory_extended_2030"}
        res_delta = self.packager.emit_package(
            package_id="PKG-SIZES", revision=3, previous_revision=2,
            client_id=self.client_id, package_type="delta",
            public_manifest=delta_manifest, private_payload=delta_private,
            audio_assets={}, output_path=delta_path
        )
        
        size_full = res_full["byte_size"]
        size_light = res_light["byte_size"]
        size_delta = res_delta["byte_size"]
        
        print(f"\n[MEASUREMENT] Full Package: {size_full:,} bytes")
        print(f"[MEASUREMENT] Light Package: {size_light:,} bytes")
        print(f"[MEASUREMENT] Mandate Delta: {size_delta:,} bytes")
        
        # Full must be substantially larger due to embedded masters
        self.assertGreater(size_full, size_light)
        self.assertGreater(size_light, size_delta)
        
        # Verify zero master bytes in delta package
        from zipfile import ZipFile
        with ZipFile(delta_path, "r") as z_delta:
            members = [m.filename for m in z_delta.infolist()]
            for m in members:
                self.assertFalse(m.startswith("masters/"), f"Delta package contains master asset: {m}")
        
        # Enforce that attempting to put audio in delta raises ValueError
        with self.assertRaises(ValueError):
            self.packager.emit_package(
                package_id="PKG-SIZES", revision=4, previous_revision=3,
                client_id=self.client_id, package_type="delta",
                public_manifest=delta_manifest, private_payload=delta_private,
                audio_assets={"illegal_audio.wav": self.audio_wav16}, output_path=self.root / "bad_delta.zavdelta"
            )
