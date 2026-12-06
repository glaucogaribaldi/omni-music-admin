"""Distribution drafts and versioned, original media in the local staging spool."""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import uuid
from datetime import date

OWNERS = {
    "recording": ("recordings", "registrazione_id", "recording_files"),
    "release": ("releases", "uscita_id", "release_files"),
}


def media_root(database):
    return Path(os.environ.get("OMA_MEDIA_SPOOL", str(Path(database).resolve()) + ".media"))


def inspect_artwork(path):
    from PIL import Image, ImageOps, UnidentifiedImageError
    try:
        with Image.open(path, formats=["JPEG"]) as image:
            if image.width * image.height > 64_000_000:
                raise ValueError("Artwork exceeds the staging decoder limit of 64 megapixels.")
            image.load()
            oriented = ImageOps.exif_transpose(image)
            data = dict(format="JPEG", width=oriented.width, height=oriented.height, mode=image.mode)
            oriented.thumbnail((320, 320))
            preview = io.BytesIO()
            oriented.convert("RGB").save(preview, format="JPEG", quality=86)
            return data, preview.getvalue()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as error:
        raise ValueError("Select a complete JPEG image.") from error


def inspect_audio(path):
    # Allow self-contained audio containers only. Unknown formats remain preserved for review.
    demuxers = "wav,w64,flac,aiff,mp3,mov,aac,ogg,asf,matroska,dsf,iff,wavpack,ape,tta,au,caf,ac3,eac3,dts,amr,mpc,mpc8,tta,mlp,truehd,sox,tak,ofr,oma"
    try:
        proc = subprocess.run(["ffprobe","-v","error","-protocol_whitelist","file",
            "-format_whitelist",demuxers,"-show_entries",
            "stream=codec_type,codec_name,sample_rate,channels,bits_per_raw_sample,bits_per_sample:format=format_name,duration",
            "-of","json",str(path)],capture_output=True,timeout=25,check=True)
        report = json.loads(proc.stdout)
        audio = next(s for s in report["streams"] if s["codec_type"] == "audio")
        return dict(codec=audio["codec_name"], sample_rate=int(audio.get("sample_rate") or 0),
                    channels=audio.get("channels"), bits=int(audio.get("bits_per_raw_sample") or audio.get("bits_per_sample") or 0),
                    container=report["format"]["format_name"],duration=report["format"].get("duration"),status="Inspected")
    except (OSError,ValueError,KeyError,StopIteration,subprocess.SubprocessError):
        return {"status":"Format review required"}


def current(db, entity, owner, client, kind):
    _, key, links = OWNERS[entity]
    row = db.execute(f"""SELECT m.file_id,m.original_name,m.sha256,m.byte_size,m.revision,m.state,d.properties,m.archive_path
        FROM {links} l JOIN media_files m USING(file_id,cliente_id) JOIN asset_details d USING(file_id)
        WHERE l.{key}=? AND l.cliente_id=? AND m.kind=? ORDER BY m.revision DESC LIMIT 1""",(owner,client,kind)).fetchone()
    if row:
        result = dict(zip(("file_id","name","sha256","bytes","revision","archive_state","properties","archive_path"),row))
        result["properties"] = json.loads(result["properties"])
        return result


def upload(db, root, entity, owner, client, kind, name, stream, length):
    if entity not in OWNERS or kind not in ("artwork","audio") or (entity=="release" and kind=="audio"):
        raise ValueError("Select a recording for audio or a release or recording for artwork.")
    table, key, links = OWNERS[entity]
    if not db.execute(f"SELECT 1 FROM {table} WHERE {key}=? AND cliente_id=?",(owner,client)).fetchone():
        raise ValueError("Unknown catalog item.")
    if not length or length < 0:
        raise ValueError("Empty file.")
    name = Path(name.replace("\\","/")).name.strip()
    if not name or len(name)>250:
        raise ValueError("Invalid filename.")
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    file_id = str(uuid.uuid4())
    final = root / file_id
    db.execute("PRAGMA foreign_keys=ON")
    try:
        with tempfile.NamedTemporaryFile(dir=root,prefix=".upload-") as temp:
            digest = hashlib.sha256()
            remaining = length
            while remaining:
                chunk = stream.read(min(1024*1024,remaining))
                if not chunk:
                    raise ValueError("Upload interrupted. Retry the original file.")
                temp.write(chunk)
                digest.update(chunk)
                remaining -= len(chunk)
            temp.flush()
            os.fsync(temp.fileno())
            props, thumb = inspect_artwork(temp.name) if kind=="artwork" else (inspect_audio(temp.name),None)
            with db:
                if not db.in_transaction:
                    db.execute("BEGIN IMMEDIATE")
                previous = current(db,entity,owner,client,kind)
                if previous and previous["sha256"]==digest.hexdigest():
                    return previous
                revision = previous["revision"]+1 if previous else 1
                os.link(temp.name,final)
                db.execute("""INSERT INTO media_files(file_id,cliente_id,kind,original_name,byte_size,sha256,revision,state)
                           VALUES(?,?,?,?,?,?,?,'queued')""",(file_id,client,kind,name,length,digest.hexdigest(),revision))
                db.execute("INSERT INTO asset_details VALUES(?,?,?)",(file_id,json.dumps(props),thumb))
                db.execute(f"INSERT INTO {links}(cliente_id,{key},file_id) VALUES(?,?,?)",(client,owner,file_id))
    except BaseException:
        final.unlink(missing_ok=True)
        raise
    return current(db,entity,owner,client,kind)


def save_release(db, client, payload):
    release = payload["release_id"]
    title = payload["title"].strip()
    fmt = payload["type"]
    tracks = payload["tracks"]
    if not title or fmt not in ("Album","EP","Single") or not isinstance(tracks,list):
        raise ValueError("Enter a title, release type and tracklist.")
    if payload.get("date"):
        date.fromisoformat(payload["date"])
    barcode = payload.get("barcode","").strip()
    if barcode and (not barcode.isascii() or not barcode.isdigit() or len(barcode) not in (12,13)):
        raise ValueError("Enter a 12 or 13 digit barcode.")
    db.execute("PRAGMA foreign_keys=ON")
    with db:
        db.execute("BEGIN IMMEDIATE")
        old=db.execute("SELECT cliente_id,version FROM releases WHERE uscita_id=?",(release,)).fetchone()
        if (old and old[0]!=client) or (old[1] if old else 0)!=payload["expected_version"]:
            raise ValueError("Reload the release before editing.")
        values = (title,{"Single":"Singolo"}.get(fmt,fmt),barcode,payload.get("label",""),payload.get("date") or None)
        if old:
            db.execute("UPDATE releases SET titolo=?,formato=?,upc_ean=?,etichetta=?,data_uscita=?,version=version+1,stato_ddex='Draft' WHERE uscita_id=?",(*values,release))
            db.execute("DELETE FROM tracklist WHERE uscita_id=?",(release,))
        else:
            db.execute("INSERT INTO releases(titolo,formato,upc_ean,etichetta,data_uscita,uscita_id,cliente_id,stato_ddex) VALUES(?,?,?,?,?,?,?,'Draft')",(*values,release,client))
        db.execute("INSERT OR REPLACE INTO release_distribution VALUES(?,?,?,?)",(client,release,payload.get("artist",""),payload.get("genre","")))
        positions={}
        for track in tracks:
            disc=track["disc"]
            if type(disc) is not int or disc<1:
                raise ValueError("Disc numbers start at 1.")
            positions[disc]=positions.get(disc,0)+1
            r=db.execute("SELECT registrazione_id FROM recordings WHERE cliente_id=? AND (registrazione_id=? OR isrc_normalized=?)",
                         (client,track["recording"],track["recording"])).fetchall()
            if len(r)!=1:
                raise ValueError("Choose a unique recording in this client catalog.")
            db.execute("INSERT INTO tracklist(cliente_id,uscita_id,disco,posizione,registrazione_id) VALUES(?,?,?,?,?)",
                       (client,release,disc,positions[disc],r[0][0]))
    return {"release_id":release,"version":(old[1] if old else 0)+1}


def decorate(db, entity, rows):
    if db.execute("PRAGMA user_version").fetchone()[0]<3:
        return
    _,key,_=OWNERS[entity]
    for row in rows:
        art=current(db,entity,row[key],row["cliente_id"],"artwork")
        row["artwork_id"]=art["file_id"] if art else None


def asset_summary(db,entity,owner,client):
    if db.execute("PRAGMA user_version").fetchone()[0]<3:
        return {}
    kinds=("artwork","audio") if entity=="recording" else ("artwork",)
    result={k:current(db,entity,owner,client,k) for k in kinds}
    if entity=="release":
        row=db.execute("SELECT artist,genre FROM release_distribution WHERE cliente_id=? AND uscita_id=?",(client,owner)).fetchone()
        result["distribution"]=dict(zip(("artist","genre"),row)) if row else {}
    for kind in kinds:
        if result[kind]:
            result[kind].pop("archive_path",None)
    return result
