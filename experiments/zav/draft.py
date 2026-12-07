"""Offline reader/writer for the synthetic, public-only .zavdraft lab profile."""
import json
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile, ZipInfo

MEMBER = "public.json"
MAX_PUBLIC_BYTES = 256 * 1024


def fields(row, **types):
    if not isinstance(row, dict) or row.keys() != types.keys():
        raise ValueError(f"Expected only these public fields: {', '.join(types)}")
    for key, typ in types.items():
        if type(row[key]) is not typ or (typ is str and not row[key].strip()):
            raise ValueError(f"Invalid value for {key}")


def unique_ids(rows):
    ids = {row["id"] for row in rows}
    if not ids or len(ids) != len(rows):
        raise ValueError("Missing or repeated catalog entities")
    return ids


def validate(manifest):
    fields(manifest, profile=str, package_id=str, revision=int,
           works=list, recordings=list, releases=list)
    if manifest["profile"] != "zav-draft/0" or manifest["revision"] < 1:
        raise ValueError("Unsupported profile or revision")
    for work in manifest["works"]:
        fields(work, id=str, title=str, writers=list)
        if not all(isinstance(s, str) and s.strip() for s in work["writers"]):
            raise ValueError("Invalid writer credit")
    works = unique_ids(manifest["works"])
    for recording in manifest["recordings"]:
        fields(recording, id=str, title=str, works=list, artist=str, producer=str)
        if not recording["works"] or not all(isinstance(w, str) and w in works for w in recording["works"]):
            raise ValueError("Recording points to an unknown work")
    recordings = unique_ids(manifest["recordings"])
    for release in manifest["releases"]:
        fields(release, id=str, title=str, upc=str, tracks=list)
        positions = set()
        for track in release["tracks"]:
            fields(track, disc=int, position=int, recording=str)
            slot = (track["disc"], track["position"])
            if min(slot) < 1 or slot in positions or track["recording"] not in recordings:
                raise ValueError("Invalid tracklist entry")
            positions.add(slot)
    unique_ids(manifest["releases"])


def write_draft(path: Path, manifest):
    if path.suffix != ".zavdraft":
        raise ValueError("The lab emits .zavdraft files only")
    validate(manifest)
    payload = json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    if len(payload) > MAX_PUBLIC_BYTES:
        raise ValueError("Public manifest exceeds lab limit")
    with ZipFile(path, "x") as archive:
        archive.writestr(ZipInfo(MEMBER), payload)


def read_draft(path: Path):
    # This profile contains a single stored JSON member. No filesystem extraction.
    if path.stat().st_size > MAX_PUBLIC_BYTES + 1024:
        raise ValueError("Draft exceeds lab limit")
    with ZipFile(path) as archive:
        members = archive.infolist()
        if len(members) != 1 or members[0].filename != MEMBER:
            raise ValueError("Unexpected archive layout")
        item = members[0]
        if item.compress_type != ZIP_STORED or item.file_size > MAX_PUBLIC_BYTES:
            raise ValueError("Unexpected draft encoding")
        manifest = json.loads(archive.read(item))
    validate(manifest)
    return manifest
