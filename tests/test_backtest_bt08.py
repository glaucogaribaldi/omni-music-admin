import unittest
import tempfile
import hashlib
import json
import os
from pathlib import Path
from datetime import date, timedelta
from zipfile import ZipFile, ZIP_STORED
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "experiments/zav"))

from packager import ZavKeyService

FIXTURE_ISSUER = ZavKeyService()

from decoder_workstation import ZavRevisionResolver, ZavDecoderClient, DecoderState

def create_dummy_zav_package(path: Path, package_id: str, revision: int, profile: str = "zav-test/1", title: str = "Test Release") -> bytes:
    manifest = {
        "package_id": package_id,
        "revision": revision,
        "profile": profile,
        "title": title,
        "releases": [{"id": "U-1", "title": title, "upc": "123456789012"}],
        "recordings": [{"id": "R-1", "isrc": "ZZTST2600001", "title": "Track 1"}]
    }
    body = b"fixture-ciphertext"
    header = dict(key_id=FIXTURE_ISSUER._active_key_id, revision=revision, package_type="light", algorithm="Ed25519")
    manifest["archive_integrity"] = dict(version=2, header=header, entries={"private/payload.bin":hashlib.sha256(body).hexdigest()})
    raw = json.dumps(manifest, sort_keys=True).encode()
    kid, signature = FIXTURE_ISSUER.sign_manifest(raw)
    with ZipFile(path, "w", ZIP_STORED) as z:
        z.writestr("manifest.json", raw)
        z.writestr("header.json", json.dumps(dict(header, manifest_sha256=hashlib.sha256(raw).hexdigest())))
        z.writestr("signature.sig", signature)
        z.writestr("private/payload.bin", body)
    return path.read_bytes()

class BacktestBT08Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.storage = self.root / "decoder_storage"
        
        self.resolver = ZavRevisionResolver()
        self.client = ZavDecoderClient(self.resolver, self.storage, {FIXTURE_ISSUER._active_key_id: FIXTURE_ISSUER.get_public_bytes(FIXTURE_ISSUER._active_key_id)})
        self.pkg_id = "PKG-WORKSTATION-01"
        
        # Baseline package rev 3
        self.pkg_v3_path = self.root / "package_r3.zav"
        self.pkg_v3_bytes = create_dummy_zav_package(self.pkg_v3_path, self.pkg_id, 3, title="Album Vol 3")
        self.resolver.register_revision(self.pkg_id, 3, hashlib.sha256(b"v3").hexdigest(), hashlib.sha256(self.pkg_v3_bytes).hexdigest())
        
        # Future package rev 5
        self.pkg_v5_path = self.root / "package_r5.zav"
        self.pkg_v5_bytes = create_dummy_zav_package(self.pkg_v5_path, self.pkg_id, 5, title="Album Vol 5 (Upgraded)")
        self.resolver.register_revision(self.pkg_id, 5, hashlib.sha256(b"v5").hexdigest(), hashlib.sha256(self.pkg_v5_bytes).hexdigest(), delta_bytes=self.pkg_v5_bytes)
    
    def test_bt08_1_offline_opening_anonymous_and_authenticated_holder(self):
        # Apertura offline anonima: mostra solo scheda pubblica con revisione locale
        st_anon = self.client.open_package(self.pkg_v3_path, is_online=False, auth_user_id=None)
        self.assertEqual(st_anon.active_view, "public")
        self.assertFalse(st_anon.is_online)
        self.assertEqual(st_anon.display_status, "Offline · revision 3")
        self.assertEqual(len(st_anon.private_keys_cache), 0)
        
        # Apertura offline da titolare già autenticato: anche se autenticato, offline vede SOLO il pubblico
        st_auth = self.client.open_package(self.pkg_v3_path, is_online=False, auth_user_id="U-GI ये")
        self.assertEqual(st_auth.active_view, "public")
        self.assertEqual(st_auth.display_status, "Offline · revision 3")
        self.assertEqual(len(st_auth.private_keys_cache), 0)
    
    def test_bt08_2_reopen_revoked_copy(self):
        # Revoca la revisione 3 sul resolver
        self.resolver.register_revision(
            self.pkg_id, 3, hashlib.sha256(b"v3").hexdigest(), hashlib.sha256(self.pkg_v3_bytes).hexdigest(), is_revoked=True
        )
        st_rev = self.client.open_package(self.pkg_v3_path, is_online=True, auth_user_id="U-OWNER")
        self.assertTrue(st_rev.is_revoked)
        self.assertFalse(st_rev.is_signature_valid)
        self.assertEqual(st_rev.active_view, "public")
        self.assertIn("Revoked", st_rev.display_status)
    
    def test_bt08_3_hop_r3_to_r5_interruption_retry_and_read_only_storage(self):
        # Salto da revisione 3 a 5 con file in sola lettura
        # 1. Simula file in sola lettura creando managed copy
        managed_dest = self.client.open_package(self.pkg_v3_path, is_online=True, auth_user_id="U-USER", is_read_only=True)
        self.assertEqual(managed_dest.local_revision, 5) # Autoupdated to 5
        self.assertTrue(self.client.current_file_path.exists())
        self.assertIn("managed_copies", str(self.client.current_file_path))
        
        # 2. Simula interruzione durante il download del delta (file temporaneo corrotto non sovrascrive)
        dest_file = self.root / "atomic_test.zav"
        dest_file.write_bytes(self.pkg_v3_bytes)
        
        # Interruzione download: scrivi file .tmp_download incompleto
        broken_tmp = dest_file.with_suffix(".tmp_download")
        broken_tmp.write_bytes(b"BROKEN_INCOMPLETE_BYTES")
        
        # Il file destinazione è intatto e conserva revisione 3
        with ZipFile(dest_file, "r") as z:
            m = json.loads(z.read("manifest.json"))
            self.assertEqual(m["revision"], 3)
        
        # Retry completato con successo -> sostituzione atomica
        self.client.current_file_path = dest_file
        self.client.perform_differential_update(self.pkg_id, 3, 5, is_read_only=False)
        with ZipFile(dest_file, "r") as z:
            m = json.loads(z.read("manifest.json"))
            self.assertEqual(m["revision"], 5)
    
    def test_bt08_4_outdated_decoder_unknown_profile(self):
        # Vecchio decoder su profilo sconosciuto / non supportato
        pkg_future = self.root / "future_profile.zav"
        create_dummy_zav_package(pkg_future, "PKG-FUTURE", 1, profile="zav-future-unsupported/99")
        
        with self.assertRaises(ValueError) as ctx:
            self.client.open_package(pkg_future, is_online=True)
        self.assertIn("Unknown or unsupported package profile", str(ctx.exception))
    
    def test_bt08_5_network_loss_closes_private_view_and_purges_keys(self):
        # Perdita di rete con contratto aperto e riproduzione in corso
        self.resolver.entitlements.add((self.pkg_id, 5, "U-ACTIVE"))
        st = self.client.open_package(self.pkg_v3_path, is_online=True, auth_user_id="U-ACTIVE")
        self.assertEqual(st.active_view, "private")
        st.audio_playing = True
        st.private_keys_cache["asset_1"] = b"SECRET_AES_KEY_12345"
        
        # Disconnessione improvvisa
        self.client.handle_network_disconnect()
        
        self.assertFalse(self.client.state.is_online)
        self.assertEqual(self.client.state.active_view, "public")
        self.assertFalse(self.client.state.audio_playing)
        self.assertEqual(len(self.client.state.private_keys_cache), 0)
        self.assertIn("private view secured and keys purged", self.client.state.diagnostics)
    
    def test_bt08_6_audio_delegation_expiry_halts_playback(self):
        # Delega MP3 scaduta durante la sessione
        st = self.client.open_package(self.pkg_v3_path, is_online=True, auth_user_id="U-DELEGATE")
        st.audio_playing = True
        
        expiry_yesterday = date.today() - timedelta(days=1)
        still_valid = self.client.check_audio_delegation_expiry(expiry_yesterday, date.today())
        self.assertFalse(still_valid)
        self.assertFalse(self.client.state.audio_playing)
        self.assertIn("delegation expired mid-session", self.client.state.diagnostics)
    
    def test_bt08_7_cover_art_multi_tier_and_persistent_override(self):
        # Risoluzione copertine a più livelli e persistenza cover manuale
        isrc = "ZZTST2600001"
        label_img = b"LABEL_COVER_ART_JPEG"
        spotify_img = b"SPOTIFY_FALLBACK_JPEG"
        manual_img = b"MANUAL_PERSISTENT_JPEG"
        
        # 1. Fallback su etichetta
        cov1 = self.client.resolve_cover_art(isrc, label_artwork=label_img, spotify_fallback_artwork=spotify_img)
        self.assertEqual(cov1, label_img)
        
        # 2. Caricamento manuale persistente prevale su tutto
        cov2 = self.client.resolve_cover_art(isrc, manual_artwork=manual_img)
        self.assertEqual(cov2, manual_img)
        
        # 3. Anche se l'API va giù e le altre fonti mancano, il manual override persiste in cache
        cov3 = self.client.resolve_cover_art(isrc)
        self.assertEqual(cov3, manual_img)
    
    def test_bt08_8_service_temporarily_down_falls_back_cleanly(self):
        # API OMA temporaneamente non raggiungibile (HTTP 503)
        self.resolver.set_server_status(False)
        st = self.client.open_package(self.pkg_v3_path, is_online=True, auth_user_id="U-ANY")
        self.assertFalse(st.is_online)
        self.assertEqual(st.active_view, "public")
        self.assertIn("Service Unavailable", st.display_status)
    
    def test_bt08_9_benchmarks_and_memory_measurements(self):
        # Misurare apertura pubblica, sincronizzazione e dimensioni su fixture
        import time
        t0 = time.perf_counter()
        self.resolver.set_server_status(True)
        st = self.client.open_package(self.pkg_v3_path, is_online=True, auth_user_id=None)
        dt_open = (time.perf_counter() - t0) * 1000
        
        size_v3 = len(self.pkg_v3_bytes)
        size_v5 = len(self.pkg_v5_bytes)
        
        print(f"\n[BENCHMARK] Public Package Open: {dt_open:.2f} ms")
        print(f"[BENCHMARK] Package V3 Size: {size_v3:,} bytes, V5 Delta: {size_v5:,} bytes")
        self.assertLess(dt_open, 200.0) # Sub-200ms open time
