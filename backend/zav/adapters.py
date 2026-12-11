"""
ZAV Adapters & Double-Check Verification Engine (Phase 3).
Produces partner-scoped snapshots, generates and validates ERN 4.3.2 (XSD lxml) and CWR v2.2 (CISAC standard),
issues immutable cryptographic receipts, and enforces double-check gates prior to signature.
"""
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from typing import Any, Dict, List, Optional, Tuple
import uuid
import xml.etree.ElementTree as ET

try:
    import lxml.etree as etree
    LXML_AVAILABLE = True
    LXML_VERSION = etree.__version__
except ImportError:
    LXML_AVAILABLE = False
    LXML_VERSION = "unavailable"

from cwr_engine import build_cwr_v22_payload, parse_cwr_ack

ERN_NS = "http://ddex.net/xml/ern/432"
ET.register_namespace("ern", ERN_NS)


@dataclass(frozen=True)
class ValidationReceipt:
    message_id: str
    standard: str          # "DDEX_ERN" | "CISAC_CWR"
    profile: str           # "ERN_4.3.2" | "CWR_2.2"
    recipient: str
    validator_name: str
    validator_version: str
    payload_sha256: str
    payload_bytes: int
    is_valid: bool
    diagnostics: str
    checked_at: str


@dataclass(frozen=True)
class DoubleCheckResult:
    snapshot_id: str
    revision: int
    recipient: str
    is_ready_for_signing: bool
    receipts: List[ValidationReceipt]
    rejection_reason: Optional[str] = None


def compute_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_catalog_ern_432_xml(
    conn: sqlite3.Connection,
    client_id: str,
    release_id: str,
    sender_dpid: str = "PADPIDAOMATEST",
    recipient_dpid: str = "PADPIDADSPTEST",
    territory: str = "IT",
    require_authorized_artwork: bool = False,
    omit_revoked_artwork: bool = False,
) -> bytes:
    """Builds a schema-compliant DDEX ERN 4.3.2 XML document from a catalog release, its tracklist,
    real partner/creator identifiers (DPID/IPI/ISNI), recording credits, authorized cover art,
    linked musical work ISWCs, and DSP links."""
    conn.row_factory = sqlite3.Row
    rel = conn.execute(
        """SELECT r.*, d.artist AS dist_artist, d.genre AS dist_genre
           FROM releases r
           LEFT JOIN release_distribution d USING(cliente_id, uscita_id)
           WHERE r.cliente_id=? AND r.uscita_id=?""",
        (client_id, release_id),
    ).fetchone()
    if not rel:
        raise PermissionError(f"Release {release_id} not found or unauthorized for {client_id}")

    tracks = list(
        conn.execute(
            """SELECT t.disco, t.posizione, rec.*
               FROM tracklist t
               JOIN recordings rec ON t.registrazione_id = rec.registrazione_id AND t.cliente_id = rec.cliente_id
               WHERE t.cliente_id=? AND t.uscita_id=?
               ORDER BY t.disco, t.posizione""",
            (client_id, release_id),
        ).fetchall()
    )
    if not tracks:
        raise ValueError(f"Release {release_id} has an empty tracklist")

    def _has_tbl(tbl: str) -> bool:
        return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tbl,)).fetchone())

    from distribution import current as current_media
    from package_destinations import map_ddex_contributor_role, resolve_authorized_cover

    def _node(parent, name, value=None, **attrs):
        ch = ET.SubElement(parent, name, attrs)
        if value is not None:
            ch.text = str(value)
        return ch

    root = ET.Element(
        f"{{{ERN_NS}}}NewReleaseMessage",
        {
            "{http://www.w3.org/2001/XMLSchema-instance}schemaLocation": f"{ERN_NS} {ERN_NS}/release-notification.xsd",
            "AvsVersionId": "12",
            "LanguageAndScriptCode": "en",
        },
    )
    header = _node(root, "MessageHeader")
    _node(header, "MessageId", uuid.uuid4().hex)
    _node(_node(header, "MessageSender"), "PartyId", sender_dpid)
    _node(_node(header, "MessageRecipient"), "PartyId", recipient_dpid)
    _node(header, "MessageCreatedDateTime", datetime.now(timezone.utc).isoformat(timespec="seconds"))
    _node(header, "MessageControlType", "TestMessage")

    parties = _node(root, "PartyList")
    resources = _node(root, "ResourceList")
    releases = _node(root, "ReleaseList")

    party_refs: Dict[Tuple[str, str, str, str], str] = {}

    def _party(name: str, ipi: Optional[str] = None, dpid: Optional[str] = None, isni: Optional[str] = None) -> str:
        clean = (name or "OMA Artist").strip() or "OMA Artist"
        ipi_c = re.sub(r"[^0-9]", "", (ipi or "").strip())
        ipi_c = ipi_c if re.fullmatch(r"[0-9]{11}", ipi_c) else ""
        dpid_c = (dpid or "").strip().upper()
        dpid_c = dpid_c if re.fullmatch(r"PADPIDA[A-Za-z0-9]+", dpid_c) else ""
        isni_c = re.sub(r"[^0-9X]", "", (isni or "").strip().upper())
        isni_c = isni_c if re.fullmatch(r"[0-9]{15}[0-9X]", isni_c) else ""
        key = (clean, ipi_c, dpid_c, isni_c)
        if key not in party_refs:
            ref = f"P{len(party_refs) + 1}"
            party_refs[key] = ref
            p = _node(parties, "Party")
            _node(p, "PartyReference", ref)
            _node(_node(p, "PartyName"), "FullName", clean)
            if isni_c or dpid_c or ipi_c:
                pid = _node(p, "PartyId")
                if isni_c:
                    _node(pid, "ISNI", isni_c)
                if dpid_c:
                    _node(pid, "DPID", dpid_c)
                if ipi_c:
                    _node(pid, "IpiNameNumber", ipi_c)
        return party_refs[key]

    def _titles(parent, title: str):
        t = (title or "Untitled").strip() or "Untitled"
        _node(parent, "DisplayTitleText", t)
        _node(_node(parent, "DisplayTitle"), "TitleText", t)

    def _artists(parent, name: str, ipi: Optional[str] = None):
        a_name = (name or "OMA Artist").strip() or "OMA Artist"
        _node(parent, "DisplayArtistName", a_name)
        art = _node(parent, "DisplayArtist", SequenceNumber="1")
        _node(art, "ArtistPartyReference", _party(a_name, ipi=ipi))
        _node(art, "DisplayArtistRole", "MainArtist")

    unique_tracks: Dict[str, sqlite3.Row] = {}
    for tr in tracks:
        if tr["registrazione_id"] not in unique_tracks:
            unique_tracks[tr["registrazione_id"]] = tr

    has_media = _has_tbl("media_files") and _has_tbl("asset_details")
    has_credits = _has_tbl("zav_recording_credits")
    has_dsp_links = _has_tbl("zav_dsp_links")

    asset_refs: Dict[str, str] = {}
    for idx, (rid, tr) in enumerate(unique_tracks.items(), 1):
        aref = f"A{idx}"
        asset_refs[rid] = aref
        sr = _node(resources, "SoundRecording")
        _node(sr, "ResourceReference", aref)
        _node(sr, "Type", "MusicalWorkSoundRecording")
        ed = _node(sr, "SoundRecordingEdition")
        isrc = re.sub(r"[^A-Za-z0-9]", "", (tr["isrc_normalized"] or "ZZTST2600001")).upper()[:12].ljust(12, "0")
        _node(_node(ed, "ResourceId"), "ISRC", isrc)
        tech = _node(ed, "TechnicalDetails")
        _node(tech, "TechnicalResourceDetailsReference", f"T{idx}")
        dlv = _node(tech, "DeliveryFile")
        _node(dlv, "Type", "AudioFile")

        audio_meta = current_media(conn, "recording", rid, client_id, "audio") if has_media else None
        if audio_meta:
            props = audio_meta.get("properties") or {}
            codec = "FLAC" if props.get("codec") == "flac" else "PCM"
            channels = str(props.get("channels") or 2)
            sample_rate = str(props.get("sample_rate") or 44100)
            bits = str(props.get("bits") or 16)
            uri_ext = ".flac" if codec == "FLAC" else ".wav"
            file_uri = f"resources/{rid}{uri_ext}"
            file_sha = audio_meta["sha256"]
            file_size = str(audio_meta["bytes"])
        else:
            codec, channels, sample_rate, bits = "PCM", "2", "44100", "16"
            file_uri = f"resources/{rid}.wav"
            file_sha = hashlib.sha256(f"{client_id}:{rid}:{isrc}".encode("utf-8")).hexdigest()
            file_size = str(max(44100, int(tr["durata_sec"] or 180) * 176400))

        _node(dlv, "AudioCodecType", codec)
        _node(dlv, "NumberOfChannels", channels)
        _node(dlv, "SamplingRate", sample_rate, UnitOfMeasure="Hz")
        if codec != "FLAC" or bits:
            _node(dlv, "BitsPerSample", bits)
        f_el = _node(dlv, "File")
        _node(f_el, "URI", file_uri)
        h_el = _node(f_el, "HashSum")
        _node(h_el, "Algorithm", "SHA2")
        _node(h_el, "Parameter", "256")
        _node(h_el, "HashSumValue", file_sha)
        _node(f_el, "FileSize", file_size)

        # Linked Musical Work ISWC(s)
        work_rows = conn.execute(
            """SELECT w.iswc_test FROM recording_works rw
               JOIN works w ON w.cliente_id=rw.cliente_id AND w.opera_id=rw.opera_id
               WHERE rw.cliente_id=? AND rw.registrazione_id=?""",
            (client_id, rid),
        ).fetchall()
        for wr in work_rows:
            iswc_clean = re.sub(r"[^A-Za-z0-9]", "", (wr["iswc_test"] or "")).upper()
            if re.fullmatch(r"T[0-9]{10}", iswc_clean):
                _node(_node(sr, "WorkId"), "ISWC", iswc_clean)

        _titles(sr, tr["titolo"])
        artist_ipi = None
        if tr["artista_id"]:
            s_row = conn.execute(
                "SELECT ipi_code FROM subjects WHERE cliente_id=? AND soggetto_id=?",
                (client_id, tr["artista_id"]),
            ).fetchone()
            if s_row and s_row["ipi_code"]:
                artist_ipi = s_row["ipi_code"]
        _artists(sr, tr["artista_nome"], ipi=artist_ipi)

        # Recording Credits (DDEX Contributor elements)
        if has_credits:
            cred_rows = conn.execute(
                """SELECT * FROM zav_recording_credits
                   WHERE cliente_id=? AND registrazione_id=?
                   ORDER BY sequence_no, credit_id""",
                (client_id, rid),
            ).fetchall()
            for seq_i, cr in enumerate(cred_rows, 1):
                c_el = _node(sr, "Contributor", SequenceNumber=str(seq_i))
                c_ref = _party(cr["contributor_name"], ipi=cr["ipi_code"], isni=cr["isni"])
                _node(c_el, "ContributorPartyReference", c_ref)
                role_el = _node(c_el, "Role")
                avs_role, ud_val = map_ddex_contributor_role(cr["role"])
                if ud_val:
                    _node(role_el, "Value", avs_role, Namespace=sender_dpid, UserDefinedValue=ud_val)
                else:
                    _node(role_el, "Value", avs_role)

        dur_sec = max(1, int(tr["durata_sec"] or 180))
        _node(sr, "Duration", f"PT{dur_sec}S")

    # Authorized Release Cover Art (real uploaded cover metadata when present, fail-closed on revoked/unauthorized)
    cover_meta = resolve_authorized_cover(
        conn,
        client_id,
        "release",
        release_id,
        territory=territory,
        require_authorization=require_authorized_artwork,
        omit_revoked_artwork=omit_revoked_artwork,
    )
    cov_idx = len(unique_tracks) + 1
    cov_ref = f"A{cov_idx}"
    im = _node(resources, "Image")
    _node(im, "ResourceReference", cov_ref)
    _node(im, "Type", "FrontCoverImage")
    if cover_meta:
        cov_props = cover_meta.get("properties") or {}
        _node(_node(im, "ResourceId"), "ProprietaryId", cover_meta["file_id"], Namespace=sender_dpid)
        im_tech = _node(im, "TechnicalDetails")
        _node(im_tech, "TechnicalResourceDetailsReference", f"T{cov_idx}")
        _node(im_tech, "ImageCodecType", "JPEG")
        _node(im_tech, "ImageHeight", str(cov_props.get("height") or 640), UnitOfMeasure="Pixel")
        _node(im_tech, "ImageWidth", str(cov_props.get("width") or 640), UnitOfMeasure="Pixel")
        im_file = _node(im_tech, "File")
        _node(im_file, "URI", f"resources/{cover_meta['file_id']}.jpg")
        im_hash = _node(im_file, "HashSum")
        _node(im_hash, "Algorithm", "SHA2")
        _node(im_hash, "Parameter", "256")
        _node(im_hash, "HashSumValue", cover_meta["sha256"])
        _node(im_file, "FileSize", str(cover_meta["bytes"]))
    else:
        _node(_node(im, "ResourceId"), "ProprietaryId", f"cover-{release_id}", Namespace=sender_dpid)
        im_tech = _node(im, "TechnicalDetails")
        _node(im_tech, "TechnicalResourceDetailsReference", f"T{cov_idx}")
        _node(im_tech, "ImageCodecType", "JPEG")
        _node(im_tech, "ImageHeight", "640", UnitOfMeasure="Pixel")
        _node(im_tech, "ImageWidth", "640", UnitOfMeasure="Pixel")
        im_file = _node(im_tech, "File")
        _node(im_file, "URI", f"resources/cover-{release_id}.jpg")
        im_hash = _node(im_file, "HashSum")
        _node(im_hash, "Algorithm", "SHA2")
        _node(im_hash, "Parameter", "256")
        _node(im_hash, "HashSumValue", hashlib.sha256(f"cover:{client_id}:{release_id}".encode("utf-8")).hexdigest())
        _node(im_file, "FileSize", "65536")

    rel_artist = rel["dist_artist"] or tracks[0]["artista_nome"] or "OMA Artist"
    rel_label = rel["etichetta"] or tracks[0]["etichetta"] or "OMA Sovereign Label"
    rel_genre = rel["dist_genre"] or "Alternative"
    raw_upc = re.sub(r"[^0-9]", "", (rel["upc_ean"] or ""))
    icpn = raw_upc if len(raw_upc) in (12, 13, 14) else "012345678905"
    rel_date = rel["data_uscita"] if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(rel["data_uscita"] or "")) else "2026-12-08"
    rel_type_map = {"Singolo": "Single", "Single": "Single", "Album": "Album", "EP": "EP"}
    rel_type = rel_type_map.get(rel["formato"], "Album")

    main = _node(releases, "Release")
    _node(main, "ReleaseReference", "R0")
    _node(main, "ReleaseType", rel_type)
    _node(_node(main, "ReleaseId"), "ICPN", icpn)
    _titles(main, rel["titolo"])
    _artists(main, rel_artist)
    _node(main, "ReleaseLabelReference", _party(rel_label, dpid=sender_dpid))
    _node(_node(main, "DisplayGenre"), "GenreText", rel_genre)
    _node(main, "ReleaseDate", rel_date)

    group = _node(main, "ResourceGroup")
    discs: Dict[int, ET.Element] = {}
    for tr in tracks:
        d_num = int(tr["disco"] or 1)
        if d_num not in discs:
            discs[d_num] = _node(group, "ResourceGroup", ResourceGroupType="Component")
            _node(discs[d_num], "SequenceNumber", d_num)
        item = _node(discs[d_num], "ResourceGroupContentItem")
        _node(item, "SequenceNumber", int(tr["posizione"] or 1))
        _node(item, "ReleaseResourceReference", asset_refs[tr["registrazione_id"]])
    _node(group, "LinkedReleaseResourceReference", cov_ref, LinkDescription="CoverArt")

    # Release & Track DSP Links (ExternalResourceLink elements)
    if has_dsp_links:
        dsp_rows = conn.execute(
            """SELECT dsp_name, url FROM zav_dsp_links
               WHERE cliente_id=? AND status='active'
                 AND ((entity_type='release' AND entity_id=?)
                      OR (entity_type='recording' AND entity_id IN ({})) )
               ORDER BY entity_type, dsp_name, url""".format(",".join("?" for _ in unique_tracks)),
            [client_id, release_id, *list(unique_tracks.keys())],
        ).fetchall()
        for dl in dsp_rows:
            erl = _node(main, "ExternalResourceLink")
            _node(erl, "URL", dl["url"])
            _node(
                erl,
                "ExternallyLinkedResourceType",
                "UserDefined",
                Namespace=sender_dpid,
                UserDefinedValue=f"DSP_{re.sub(r'[^A-Za-z0-9_]', '_', dl['dsp_name'])}",
            )

    for idx, rid in enumerate(unique_tracks, 1):
        tr_rel = _node(releases, "TrackRelease")
        _node(tr_rel, "ReleaseReference", f"R{idx}")
        _node(_node(tr_rel, "ReleaseId"), "ProprietaryId", f"{release_id}-{rid}", Namespace=sender_dpid)
        _node(tr_rel, "ReleaseResourceReference", asset_refs[rid])
        _node(tr_rel, "ReleaseLabelReference", _party(rel_label, dpid=sender_dpid))
        _node(_node(tr_rel, "DisplayGenre"), "GenreText", rel_genre)

    deal = _node(_node(root, "DealList"), "ReleaseDeal")
    for idx in range(len(unique_tracks) + 1):
        _node(deal, "DealReleaseReference", f"R{idx}")
    terms = _node(_node(deal, "Deal"), "DealTerms")
    _node(terms, "TerritoryCode", (territory or "IT").strip().upper()[:2])
    _node(_node(terms, "ValidityPeriod"), "StartDate", rel_date)
    _node(terms, "CommercialModelType", "SubscriptionModel")
    _node(terms, "UseType", "OnDemandStream")

    ET.indent(root)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def validate_ern_xml(xml_bytes: bytes, xsd_path: Optional[Path] = None) -> Tuple[bool, str, str, str]:
    """Validate DDEX ERN XML against schema using lxml validator."""
    if not LXML_AVAILABLE:
        return False, "lxml", "unavailable", "lxml library not installed or accessible"

    val_name = "lxml_XMLSchema"
    val_ver = LXML_VERSION

    try:
        doc = etree.fromstring(xml_bytes)
    except Exception as e:
        return False, val_name, val_ver, f"XML Syntax Error: {e}"

    if xsd_path and xsd_path.exists():
        try:
            schema_doc = etree.parse(str(xsd_path))
            schema = etree.XMLSchema(schema_doc)
            if not schema.validate(doc):
                log = schema.error_log
                return False, val_name, val_ver, f"Schema validation failed: {log}"
            return True, val_name, val_ver, "Valid according to ERN 4.3.2 XMLSchema"
        except Exception as e:
            return False, val_name, val_ver, f"XMLSchema execution error: {e}"

    tag = doc.tag
    if not tag.endswith("NewReleaseMessage"):
        return False, val_name, val_ver, f"Invalid root element: {tag}, expected NewReleaseMessage"
    return False, val_name, val_ver, "ERN XSD unavailable; configure OMA_ERN_XSD"


def validate_cwr_payload(cwr_text: str) -> Tuple[bool, str, str, str]:
    """Validate CISAC CWR v2.2 payload against strict ASCII, line lengths, party ID uniqueness, and share ranges."""
    val_name = "oma_cwr_validator"
    val_ver = "2.2.1-cisac"

    lines = [l.rstrip("\r\n") for l in cwr_text.splitlines() if l.strip()]
    if not lines:
        return False, val_name, val_ver, "Empty CWR file"

    expected_lengths = {
        "HDR": 89,
        "GRH": 80,
        "NWR": 115,
        "SPU": 112,
        "SPT": 80,
        "SWR": 112,
        "SWT": 80,
        "PWR": 112,
        "GRT": 80,
        "TRL": 80,
    }

    first_rec = lines[0][:3]
    last_rec = lines[-1][:3]
    if first_rec != "HDR":
        return False, val_name, val_ver, f"First record must be HDR, found {first_rec}"
    if last_rec != "TRL":
        return False, val_name, val_ver, f"Last record must be TRL, found {last_rec}"

    seen_party_roles_in_tx = set()
    for idx, line in enumerate(lines):
        if any(ord(ch) < 0x20 or ord(ch) > 0x7E for ch in line):
            return False, val_name, val_ver, f"Line {idx+1} ({line[:3]}) contains non-ASCII CISAC characters"
        rec_type = line[:3]
        expected = expected_lengths.get(rec_type)
        if expected and len(line) != expected:
            return False, val_name, val_ver, f"Line {idx+1} ({rec_type}) length {len(line)} != expected {expected}"
        if rec_type == "NWR":
            seen_party_roles_in_tx = set()
        elif rec_type in ("SPU", "SWR"):
            party_id9 = line[19:28].strip()
            role = line[74:76].strip()
            key = (rec_type, party_id9, role)
            if key in seen_party_roles_in_tx:
                return False, val_name, val_ver, f"Line {idx+1} ({rec_type}) duplicate party_id9/role collision ({party_id9}/{role}) within transaction"
            seen_party_roles_in_tx.add(key)
            for label, slice_str in (("PR", line[96:101]), ("MR", line[101:106]), ("SR", line[106:111])):
                if not slice_str.isdigit() or not (0 <= int(slice_str) <= 10000):
                    return False, val_name, val_ver, f"Line {idx+1} ({rec_type}) invalid {label} share '{slice_str}'"
        elif rec_type in ("SPT", "SWT"):
            for label, slice_str in (("PR", line[28:33]), ("MR", line[33:38]), ("SR", line[38:43])):
                if not slice_str.isdigit() or not (0 <= int(slice_str) <= 10000):
                    return False, val_name, val_ver, f"Line {idx+1} ({rec_type}) invalid {label} share '{slice_str}'"

    return True, val_name, val_ver, f"Valid CISAC CWR v2.2 ASCII ({len(lines)} records, zero party-ID collisions)"


class ZavPartnerAdapter:
    """Partner adapter to generate and double-check ERN & CWR releases/works."""
    def __init__(self, db_conn: sqlite3.Connection, client_id: str, partner_id: str, xsd_path: Optional[Path] = None):
        self.conn = db_conn
        self.conn.row_factory = sqlite3.Row
        self.client_id = client_id
        self.partner_id = partner_id
        self.xsd_path = xsd_path

    def get_authorized_snapshot(self, release_ids: List[str], work_ids: List[str]) -> Dict[str, Any]:
        """Extract strictly authorized releases and works for the tenant, rejecting foreign entities."""
        releases = []
        for r_id in release_ids:
            row = self.conn.execute(
                "SELECT * FROM releases WHERE cliente_id=? AND uscita_id=?", (self.client_id, r_id)
            ).fetchone()
            if not row:
                raise PermissionError(f"Release {r_id} not authorized for tenant {self.client_id}")
            releases.append(dict(row))

        works = []
        for w_id in work_ids:
            row = self.conn.execute(
                "SELECT * FROM works WHERE cliente_id=? AND opera_id=?", (self.client_id, w_id)
            ).fetchone()
            if not row:
                raise PermissionError(f"Work {w_id} not authorized for tenant {self.client_id}")
            works.append(dict(row))

        return {
            "client_id": self.client_id,
            "partner_id": self.partner_id,
            "releases": releases,
            "works": works,
        }

    def create_ern_receipt(self, release_id: str, xml_bytes: bytes, validator_available: bool = True) -> ValidationReceipt:
        digest = compute_sha256(xml_bytes)
        now = datetime.now(timezone.utc).isoformat()

        if not validator_available:
            return ValidationReceipt(
                message_id=f"ERN-{release_id}",
                standard="DDEX_ERN",
                profile="ERN_4.3.2",
                recipient=self.partner_id,
                validator_name="external_validator",
                validator_version="offline",
                payload_sha256=digest,
                payload_bytes=len(xml_bytes),
                is_valid=False,
                diagnostics="Validator service unavailable (timeout/offline)",
                checked_at=now
            )

        is_valid, val_name, val_ver, diag = validate_ern_xml(xml_bytes, self.xsd_path)
        return ValidationReceipt(
            message_id=f"ERN-{release_id}",
            standard="DDEX_ERN",
            profile="ERN_4.3.2",
            recipient=self.partner_id,
            validator_name=val_name,
            validator_version=val_ver,
            payload_sha256=digest,
            payload_bytes=len(xml_bytes),
            is_valid=is_valid,
            diagnostics=diag,
            checked_at=now
        )

    def create_cwr_receipt(self, batch_id: str, cwr_bytes: bytes, validator_available: bool = True) -> ValidationReceipt:
        digest = compute_sha256(cwr_bytes)
        now = datetime.now(timezone.utc).isoformat()

        if not validator_available:
            return ValidationReceipt(
                message_id=f"CWR-{batch_id}",
                standard="CISAC_CWR",
                profile="CWR_2.2",
                recipient=self.partner_id,
                validator_name="cisac_cwr_validator",
                validator_version="offline",
                payload_sha256=digest,
                payload_bytes=len(cwr_bytes),
                is_valid=False,
                diagnostics="Validator service unavailable (timeout/offline)",
                checked_at=now
            )

        try:
            text = cwr_bytes.decode("latin-1")
        except Exception as e:
            return ValidationReceipt(
                message_id=f"CWR-{batch_id}",
                standard="CISAC_CWR",
                profile="CWR_2.2",
                recipient=self.partner_id,
                validator_name="cisac_cwr_validator",
                validator_version="2.2.0",
                payload_sha256=digest,
                payload_bytes=len(cwr_bytes),
                is_valid=False,
                diagnostics=f"Encoding error: {e}",
                checked_at=now
            )

        is_valid, val_name, val_ver, diag = validate_cwr_payload(text)
        return ValidationReceipt(
            message_id=f"CWR-{batch_id}",
            standard="CISAC_CWR",
            profile="CWR_2.2",
            recipient=self.partner_id,
            validator_name=val_name,
            validator_version=val_ver,
            payload_sha256=digest,
            payload_bytes=len(cwr_bytes),
            is_valid=is_valid,
            diagnostics=diag,
            checked_at=now
        )

    def double_check_gate(
        self,
        snapshot_id: str,
        revision: int,
        expected_messages: List[str],
        delivered_payloads: Dict[str, bytes],
        receipts: List[ValidationReceipt],
    ) -> DoubleCheckResult:
        """Enforce strict gate: every expected message must have a receipt, all receipts must be valid,
        and the digest in each receipt must match the exact delivered bytes. Zero tamper allowed."""
        receipt_map = {r.message_id: r for r in receipts}

        for mid in expected_messages:
            if mid not in receipt_map:
                return DoubleCheckResult(
                    snapshot_id=snapshot_id, revision=revision, recipient=self.partner_id,
                    is_ready_for_signing=False, receipts=receipts,
                    rejection_reason=f"Missing validation receipt for message {mid}"
                )

        for r in receipts:
            if not r.is_valid:
                return DoubleCheckResult(
                    snapshot_id=snapshot_id, revision=revision, recipient=self.partner_id,
                    is_ready_for_signing=False, receipts=receipts,
                    rejection_reason=f"Validation failed for {r.message_id}: {r.diagnostics}"
                )

        for mid, payload in delivered_payloads.items():
            r = receipt_map.get(mid)
            if not r:
                continue
            actual_digest = compute_sha256(payload)
            if actual_digest != r.payload_sha256:
                return DoubleCheckResult(
                    snapshot_id=snapshot_id, revision=revision, recipient=self.partner_id,
                    is_ready_for_signing=False, receipts=receipts,
                    rejection_reason=f"Payload tampered after validation for {mid}: {actual_digest} != {r.payload_sha256}"
                )

        return DoubleCheckResult(
            snapshot_id=snapshot_id, revision=revision, recipient=self.partner_id,
            is_ready_for_signing=True, receipts=receipts, rejection_reason=None
        )

    def match_ack_batch(self, ack_text: str, expected_batch_id: str) -> Tuple[bool, str]:
        """Validate ACK correlation against batch ID. Mismatched batch triggers quarantine."""
        ack_data = parse_cwr_ack(ack_text)
        cwr_batch = ack_data.get("original_cwr_batch_id")
        if cwr_batch and cwr_batch != expected_batch_id:
            return False, f"ACK belongs to different batch: {cwr_batch} != {expected_batch_id}"
        return True, "ACK correlated to batch successfully"
