"""One transaction for a draft work, its CWR interests and both replica requests."""
import sqlite3

ROLES = {'A','AR','C','CA','SR','TR','AD','SA','SE','E','ES','AM','PA','AQ'}

def save_work(conn, client, work_id, title, iswc, expected_version, interests):
    if not isinstance(title, str) or not title.strip() or not work_id or type(expected_version) is not int:
        raise ValueError("A title, work ID and expected revision are required.")
    if not isinstance(interests, list):
        raise ValueError("Interests must be a list.")
    checked = []
    for item in interests:
        if item['role'] not in ROLES or item['basis'] not in ('ownership','collection'):
            raise ValueError("Review the party role and share type.")
        values = [item.get(key) for key in ('pr','mr','sr')]
        if any(v is not None and (type(v) is not int or not 0 <= v <= 10000) for v in values):
            raise ValueError("Enter shares in hundredths of one percentage point.")
        checked.append((client,work_id,item['party_id'],item['role'],item['basis'],item.get('territory',''),*values))
    conn.execute("PRAGMA foreign_keys=ON")
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT cliente_id,version FROM works WHERE opera_id=?",(work_id,)).fetchone()
        if row and row[0] != client:
            raise PermissionError("Work belongs to another client.")
        if expected_version != (row[1] if row else 0):
            raise ValueError("This work has a newer revision. Reload before saving.")
        if row:
            conn.execute("UPDATE works SET titolo=?,iswc_test=?,version=version+1 WHERE opera_id=?",(title.strip(),iswc,work_id))
            conn.execute("DELETE FROM cwr_interests WHERE opera_id=?",(work_id,))
        else:
            conn.execute("INSERT INTO works(opera_id,cliente_id,titolo,iswc_test,stato_deposito,version) VALUES(?,?,?,?,'Draft',1)",
                         (work_id,client,title.strip(),iswc))
        conn.executemany("INSERT INTO cwr_interests(cliente_id,opera_id,soggetto_id,role,basis,territory,pr,mr,sr) VALUES(?,?,?,?,?,?,?,?,?)",checked)
    return expected_version+1


def add_recording(conn, client, payload):
    """Create one recording and link the selected works in one transaction."""
    import re
    import uuid
    recording = str(uuid.UUID(payload["recording_id"]))
    title = payload["title"].strip()
    isrc = payload["isrc"].replace("-", "").strip().upper()
    catalog, artist = payload["catalog_id"], payload["artist_id"]
    duration = payload["duration"]
    if not title or not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{3}[0-9]{7}",isrc) or type(duration) is not int or duration<=0:
        raise ValueError("Check the recording title, ISRC and duration.")
    works = payload["work_ids"]
    if not isinstance(works,list) or len(set(works))!=len(works):
        raise ValueError("Supply unique work IDs in recording order.")
    conn.execute("PRAGMA foreign_keys=ON")
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        name=conn.execute("SELECT nome_fittizio FROM subjects WHERE cliente_id=? AND soggetto_id=?",(client,artist)).fetchone()
        if not name:
            raise ValueError("Choose an artist in the client's catalog.")
        conn.execute("""INSERT INTO recordings(registrazione_id,catalogo_id,cliente_id,isrc_original,isrc_normalized,
            titolo,versione,artista_id,artista_nome,durata_sec,anno,stato_file) VALUES(?,?,?,?,?,?,'Studio',?,?,?,NULL,'Awaiting upload')""",
            (recording,catalog,client,payload["isrc"],isrc,title,artist,name[0],duration))
        if not works:
            work_id=str(uuid.uuid4())
            conn.execute("INSERT INTO works(opera_id,cliente_id,titolo,stato_deposito,version) VALUES(?,?,?,'Draft',1)",(work_id,client,title))
            works=[work_id]
        for position,work in enumerate(works,1):
            conn.execute("""INSERT INTO recording_works(cliente_id,registrazione_id,opera_id,ordine,relazione,fonte,stato,verificatore)
                         VALUES(?,?,?,?,'Performance','Staging editor','Draft',NULL)""",(client,recording,work,position))
    return {"recording_id":recording,"work_ids":works}
