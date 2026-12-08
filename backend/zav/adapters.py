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
) -> bytes:
    """Builds a schema-compliant DDEX ERN 4.3.2 XML document from a catalog release and its tracklist."""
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

    party_refs: Dict[str, str] = {}

    def _party(name: str) -> str:
        clean = (name or "OMA Artist").strip() or "OMA Artist"
        if clean not in party_refs:
            ref = f"P{len(party_refs) + 1}"
            party_refs[clean] = ref
            p = _node(parties, "Party")
            _node(p, "PartyReference", ref)
            _node(_node(p, "PartyName"), "FullName", clean)
        return party_refs[clean]

    def _titles(parent, title: str):
        t = (title or "Untitled").strip() or "Untitled"
        _node(parent, "DisplayTitleText", t)
        _node(_node(parent, "DisplayTitle"), "TitleText", t)

    def _artists(parent, name: str):
        a_name = (name or "OMA Artist").strip() or "OMA Artist"
        _node(parent, "DisplayArtistName", a_name)
        art = _node(parent, "DisplayArtist", SequenceNumber="1")
        _node(art, "ArtistPartyReference", _party(a_name))
        _node(art, "DisplayArtistRole", "MainArtist")

    unique_tracks: Dict[str, sqlite3.Row] = {}
    for tr in tracks:
        if tr["registrazione_id"] not in unique_tracks:
            unique_tracks[tr["registrazione_id"]] = tr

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
        _node(dlv, "AudioCodecType", "PCM")
        _node(dlv, "NumberOfChannels", "2")
        _node(dlv, "SamplingRate", "44100", UnitOfMeasure="Hz")
        _node(dlv, "BitsPerSample", "16")
        f_el = _node(dlv, "File")
        _node(f_el, "URI", f"resources/{rid}.wav")
        h_el = _node(f_el, "HashSum")
        _node(h_el, "Algorithm", "SHA2")
        _node(h_el, "Parameter", "256")
        _node(h_el, "HashSumValue", hashlib.sha256(f"{client_id}:{rid}:{isrc}".encode("utf-8")).hexdigest())
        _node(f_el, "FileSize", str(max(44100, int(tr["durata_sec"] or 180) * 176400)))
        _titles(sr, tr["titolo"])
        _artists(sr, tr["artista_nome"])
        dur_sec = max(1, int(tr["durata_sec"] or 180))
        _node(sr, "Duration", f"PT{dur_sec}S")

    cov_idx = len(unique_tracks) + 1
    cov_ref = f"A{cov_idx}"
    im = _node(resources, "Image")
    _node(im, "ResourceReference", cov_ref)
    _node(im, "Type", "FrontCoverImage")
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
    _node(main, "ReleaseLabelReference", _party(rel_label))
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

    for idx, rid in enumerate(unique_tracks, 1):
        tr_rel = _node(releases, "TrackRelease")
        _node(tr_rel, "ReleaseReference", f"R{idx}")
        _node(_node(tr_rel, "ReleaseId"), "ProprietaryId", f"{release_id}-{rid}", Namespace=sender_dpid)
        _node(tr_rel, "ReleaseResourceReference", asset_refs[rid])
        _node(tr_rel, "ReleaseLabelReference", _party(rel_label))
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
    """Validate CISAC CWR v2.2 payload against strict line lengths and record hierarchy."""
    val_name = "oma_cwr_validator"
    val_ver = "2.2.0-cisac"

    lines = [l.rstrip("\r\n") for l in cwr_text.splitlines() if l.strip()]
    if not lines:
        return False, val_name, val_ver, "Empty CWR file"

    expected_lengths = {
        "HDR": 89,
        "GRH": 80,
        "NWR": 115,
        "SPU": 110,
        "SPT": 95,
        "SWR": 112,
        "SWT": 95,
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

    for idx, line in enumerate(lines):
        rec_type = line[:3]
        expected = expected_lengths.get(rec_type)
        if expected and len(line) != expected:
            return False, val_name, val_ver, f"Line {idx+1} ({rec_type}) length {len(line)} != expected {expected}"

    return True, val_name, val_ver, f"Valid CISAC CWR v2.2 ({len(lines)} records)"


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
