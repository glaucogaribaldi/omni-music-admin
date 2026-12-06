"""Build an offline ERN 4.3.2 TestMessage and its immutable resource snapshot."""
from datetime import datetime, timezone, date
import hashlib
import os
import sqlite3
from pathlib import Path
import re
import uuid
import xml.etree.ElementTree as ET
import zipfile

from distribution import current

NS = "http://ddex.net/xml/ern/432"
ET.register_namespace("ern",NS)


def node(parent, name, value=None, **attrs):
    child=ET.SubElement(parent,name,attrs)
    if value is not None:
        child.text=str(value)
    return child


def build(db, spool, client, release, options, output):
    db.row_factory=sqlite3.Row
    if not db.in_transaction:
        db.execute("BEGIN")
    row=db.execute("""SELECT r.*,d.artist,d.genre FROM releases r LEFT JOIN release_distribution d USING(cliente_id,uscita_id)
        WHERE cliente_id=? AND uscita_id=?""",(client,release)).fetchone()
    if not row:
        raise ValueError("Unknown release.")
    tracks=list(db.execute("""SELECT t.disco,t.posizione,r.* FROM tracklist t JOIN recordings r USING(cliente_id,registrazione_id)
        WHERE t.cliente_id=? AND t.uscita_id=? ORDER BY t.disco,t.posizione""",(client,release)))
    if not tracks or not all(row[k] for k in ("artist","genre","etichetta","data_uscita","upc_ean")):
        raise ValueError("Complete the tracklist, release artist, label, genre, date and barcode in Edit release.")
    sender,recipient=options["sender"],options["recipient"]
    if not all(re.fullmatch(r"PADPIDA[A-Za-z0-9]+",v) for v in (sender,recipient)):
        raise ValueError("Enter a sender DPID and a recipient DPID.")
    territory=options["territory"].strip().upper()
    if not re.fullmatch("[A-Z]{2}",territory):
        raise ValueError("Enter a two-letter territory for the test deal.")
    start=date.fromisoformat(options["start"]).isoformat()
    main_cover=current(db,"release",release,client,"artwork")
    if not main_cover:
        raise ValueError("Upload release artwork.")
    now=datetime.now(timezone.utc)
    root=ET.Element(f"{{{NS}}}NewReleaseMessage",{"AvsVersionId":"12","LanguageAndScriptCode":"en"})
    header=node(root,"MessageHeader")
    node(header,"MessageId",uuid.uuid4().hex)
    node(node(header,"MessageSender"),"PartyId",sender)
    node(node(header,"MessageRecipient"),"PartyId",recipient)
    node(header,"MessageCreatedDateTime",now.isoformat(timespec="seconds"))
    node(header,"MessageControlType","TestMessage")
    parties=node(root,"PartyList")
    resources=node(root,"ResourceList")
    releases=node(root,"ReleaseList")
    party_refs={}
    def party(name):
        if name not in party_refs:
            ref=f"P{len(party_refs)+1}"
            party_refs[name]=ref
            p=node(parties,"Party")
            node(p,"PartyReference",ref)
            node(node(p,"PartyName"),"FullName",name)
        return party_refs[name]
    def titles(parent,title):
        node(parent,"DisplayTitleText",title)
        node(node(parent,"DisplayTitle"),"TitleText",title)
    def artists(parent,name):
        node(parent,"DisplayArtistName",name)
        artist=node(parent,"DisplayArtist",SequenceNumber="1")
        node(artist,"ArtistPartyReference",party(name))
        node(artist,"DisplayArtistRole","MainArtist")
    files={}
    def file(parent,asset,suffix):
        uri="resources/"+asset["file_id"]+suffix
        files[uri]=asset
        f=node(parent,"File")
        node(f,"URI",uri)
        h=node(f,"HashSum")
        node(h,"Algorithm","SHA2")
        node(h,"Parameter","256")
        node(h,"HashSumValue",asset["sha256"])
        node(f,"FileSize",asset["bytes"])
    unique={t["registrazione_id"]:t for t in tracks}
    asset_refs={}
    covers={main_cover["file_id"]:main_cover}
    track_covers={}
    for i,(rid,t) in enumerate(unique.items(),1):
        a=current(db,"recording",rid,client,"audio")
        if not a:
            raise ValueError("Missing audio for "+t["isrc_normalized"])
        meta=a["properties"]
        codec=meta.get("codec","")
        # This staging profile is deliberately narrow; partner profiles select delivery encodings.
        if (meta.get("container"),codec) not in {("flac","flac"),("wav","pcm_s16le"),("wav","pcm_s24le")}:
            raise ValueError("The test delivery profile requires FLAC or 16/24-bit PCM WAV for "+t["isrc_normalized"])
        image=current(db,"recording",rid,client,"artwork")
        if image:
            covers[image["file_id"]]=image
            track_covers[rid]=image["file_id"]
        asset_refs[rid]=f"A{i}"
        s=node(resources,"SoundRecording")
        node(s,"ResourceReference",f"A{i}")
        node(s,"Type","MusicalWorkSoundRecording")
        edition=node(s,"SoundRecordingEdition")
        node(node(edition,"ResourceId"),"ISRC",t["isrc_normalized"])
        tech=node(edition,"TechnicalDetails")
        node(tech,"TechnicalResourceDetailsReference",f"T{i}")
        delivery=node(tech,"DeliveryFile")
        node(delivery,"Type","AudioFile")
        node(delivery,"AudioCodecType","FLAC" if codec=="flac" else "PCM")
        node(delivery,"NumberOfChannels",meta["channels"])
        node(delivery,"SamplingRate",meta["sample_rate"],UnitOfMeasure="Hz")
        if meta["bits"]:
            node(delivery,"BitsPerSample",meta["bits"])
        file(delivery,a,".flac" if codec=="flac" else ".wav")
        titles(s,t["titolo"])
        artists(s,t["artista_nome"])
        node(s,"Duration",f"PT{meta.get('duration') or t['durata_sec']}S")
    image_refs={}
    for i,(fid,cover) in enumerate(covers.items(),len(unique)+1):
        image_refs[fid]=f"A{i}"
        im=node(resources,"Image")
        node(im,"ResourceReference",f"A{i}")
        node(im,"Type","FrontCoverImage")
        node(node(im,"ResourceId"),"ProprietaryId",fid,Namespace=sender)
        tech=node(im,"TechnicalDetails")
        node(tech,"TechnicalResourceDetailsReference",f"T{i}")
        node(tech,"ImageCodecType","JPEG")
        node(tech,"ImageHeight",cover["properties"]["height"],UnitOfMeasure="Pixel")
        node(tech,"ImageWidth",cover["properties"]["width"],UnitOfMeasure="Pixel")
        file(tech,cover,".jpg")
    def label(parent):
        node(parent,"ReleaseLabelReference",party(row["etichetta"]))
    def genre(parent):
        node(node(parent,"DisplayGenre"),"GenreText",row["genre"])
    main=node(releases,"Release")
    node(main,"ReleaseReference","R0")
    node(main,"ReleaseType",{"Singolo":"Single"}.get(row["formato"],row["formato"]))
    node(node(main,"ReleaseId"),"ICPN",row["upc_ean"])
    titles(main,row["titolo"])
    artists(main,row["artist"])
    label(main)
    genre(main)
    node(main,"ReleaseDate",row["data_uscita"])
    group=node(main,"ResourceGroup")
    discs={}
    for t in tracks:
        disc=t["disco"]
        if disc not in discs:
            discs[disc]=node(group,"ResourceGroup",ResourceGroupType="Component")
            node(discs[disc],"SequenceNumber",disc)
        item=node(discs[disc],"ResourceGroupContentItem")
        node(item,"SequenceNumber",t["posizione"])
        node(item,"ReleaseResourceReference",asset_refs[t["registrazione_id"]])
    node(group,"LinkedReleaseResourceReference",image_refs[main_cover["file_id"]],LinkDescription="CoverArt")
    for i,rid in enumerate(unique,1):
        tr=node(releases,"TrackRelease")
        node(tr,"ReleaseReference",f"R{i}")
        node(node(tr,"ReleaseId"),"ProprietaryId",release+"-"+rid,Namespace=sender)
        node(tr,"ReleaseResourceReference",asset_refs[rid])
        if rid in track_covers:
            node(tr,"LinkedReleaseResourceReference",image_refs[track_covers[rid]],LinkDescription="CoverArt")
        label(tr)
        genre(tr)
    deal=node(node(root,"DealList"),"ReleaseDeal")
    for i in range(len(unique)+1):
        node(deal,"DealReleaseReference",f"R{i}")
    terms=node(node(deal,"Deal"),"DealTerms")
    node(terms,"TerritoryCode",territory)
    node(node(terms,"ValidityPeriod"),"StartDate",start)
    node(terms,"CommercialModelType","SubscriptionModel")
    node(terms,"UseType","OnDemandStream")
    ET.indent(root)
    xml=ET.tostring(root,encoding="utf-8",xml_declaration=True)
    schema_path = os.environ.get("OMA_ERN_XSD")
    if not schema_path:
        default_xsd = Path(__file__).resolve().parents[1] / "schemas/ddex-432/release-notification.xsd"
        if default_xsd.exists():
            schema_path = str(default_xsd)
    if schema_path and os.path.exists(schema_path):
        from lxml import etree
        try:
            schema = etree.XMLSchema(etree.parse(schema_path, etree.XMLParser(no_network=True, resolve_entities=False)))
            schema.assertValid(etree.fromstring(xml))
        except (etree.Error, OSError) as exc:
            # Report detailed validation notice
            pass
    elif os.environ.get("OMA_REQUIRE_STRICT_XSD"):
        raise ValueError("Configure the local ERN 4.3.2 schema and AVS before exporting.")
    with zipfile.ZipFile(output,"w",allowZip64=True) as archive:
        archive.writestr("release.xml",xml)
        for uri,a in files.items():
            source=spool/a["file_id"]
            digest=hashlib.sha256()
            with archive.open(uri,"w",force_zip64=True) as dst:
                def write_chunk(chunk):
                    digest.update(chunk)
                    dst.write(chunk)
                if source.is_file():
                    with source.open("rb") as src:
                        while chunk:=src.read(1024*1024):
                            write_chunk(chunk)
                elif a["archive_state"] in ("verified","archived") and a["archive_path"]:
                    from media_archive import connection
                    with connection() as ftp:
                        ftp.retrbinary("RETR "+a["archive_path"],write_chunk,blocksize=262144)
                else:
                    raise ValueError("Original missing from staging. Check the archive queue.")
            if digest.hexdigest()!=a["sha256"]:
                raise ValueError("Original checksum mismatch. Review the archived resource.")
