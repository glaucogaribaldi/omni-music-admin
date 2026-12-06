"""Publish pending work revisions to private, dedicated Google Sheets register tabs."""
import argparse
import fcntl
import json
from pathlib import Path
import sqlite3

HEADER = ["Client ID","Work ID","Title","ISWC","Revision","Party ID","Party name","IPI","Role","Basis","Territory","PR","MR","SR","Linked ISRCs","Society work codes"]
TAB = "OMA CWR Register"


def snapshot(db, client, work):
    records = db.execute("""SELECT * FROM cwr_master_register WHERE client_id=? AND work_id=?
                            ORDER BY party_id,role,basis,territory""", (client,work)).fetchall()
    isrcs = [r[0] for r in db.execute("""SELECT DISTINCT r.isrc_normalized FROM recordings r
             JOIN recording_works rw USING(registrazione_id) WHERE rw.opera_id=? ORDER BY 1""",(work,))]
    codes = db.execute("SELECT ente,tipo,codice FROM work_codes WHERE opera_id=? ORDER BY ente,tipo,codice",(work,)).fetchall()
    related = [", ".join(isrcs), json.dumps([list(r) for r in codes],ensure_ascii=False)]
    return [[("" if v is None else f"{v:05d}" if i>=11 else v) for i,v in enumerate(row)] + related for row in records]


def flush_one(db, sheet, scope, client, work, publish):
    # Reserve deterministic physical rows before the remote request. A retry reuses them.
    with db:
        db.execute("BEGIN IMMEDIATE")
        queued = db.execute("""SELECT version,applied_version FROM cwr_replica_queue
                              WHERE scope=? AND client_id=? AND work_id=?""",(scope,client,work)).fetchone()
        if not queued or queued[0]==queued[1]:
            return
        revision = queued[0]
        rows = snapshot(db,client,work)
        prior = dict(db.execute("SELECT row_no,previous_json FROM cwr_sheet_rows WHERE sheet_id=? AND work_id=? ORDER BY slot",(sheet,work)))
        slots = list(prior)
        next_row = db.execute("SELECT coalesce(max(row_no),1)+1 FROM cwr_sheet_rows WHERE sheet_id=?",(sheet,)).fetchone()[0]
        for slot in range(len(slots),len(rows)):
            db.execute("INSERT INTO cwr_sheet_rows(sheet_id,work_id,slot,row_no) VALUES(?,?,?,?)",(sheet,work,slot,next_row))
            slots.append(next_row)
            next_row += 1
        values = {row_no:(rows[i] if i<len(rows) else [""]*len(HEADER)) for i,row_no in enumerate(slots)}
    publish(sheet,values,{n:json.loads(prior[n]) if prior.get(n) else [] for n in values})
    with db:
        db.executemany("UPDATE cwr_sheet_rows SET previous_json=? WHERE sheet_id=? AND row_no=?",
                       [(json.dumps(v),sheet,n) for n,v in values.items()])
        db.execute("""UPDATE cwr_replica_queue SET applied_version=? WHERE scope=? AND client_id=? AND work_id=?""",
                   (revision,scope,client,work))


class Sheets:
    def __init__(self):
        import google.auth
        from google.auth.transport.requests import AuthorizedSession
        credentials,_ = google.auth.default(scopes=["https://www.googleapis.com/auth/spreadsheets"])
        self.session = AuthorizedSession(credentials)
        self.grids = {}

    def request(self, method, url, **kwargs):
        response = self.session.request(method,url,timeout=40,**kwargs)
        response.raise_for_status()
        return response.json()

    def __call__(self, sheet, values, previous):
        from urllib.parse import quote
        base = "https://sheets.googleapis.com/v4/spreadsheets/"+quote(sheet,safe="")
        if sheet not in self.grids:
            meta = self.request("GET",base,params={"fields":"sheets(properties(sheetId,title,gridProperties(rowCount,columnCount)))"})
            props = next((s["properties"] for s in meta["sheets"] if s["properties"]["title"]==TAB),None)
            if not props:
                r = self.request("POST",base+":batchUpdate",json={"requests":[{"addSheet":{"properties":{"title":TAB,"gridProperties":{"frozenRowCount":1}}}}]})
                props = r["replies"][0]["addSheet"]["properties"]
                self.request("PUT",base+"/values/"+quote(f"'{TAB}'!A1:P1",safe=""),params={"valueInputOption":"RAW"},json={"values":[HEADER]})
            else:
                heading = self.request("GET",base+"/values/"+quote(f"'{TAB}'!A1:P1",safe="")).get("values",[])
                if heading != [HEADER]:
                    raise ValueError("Check the existing register header before resuming.")
            self.grids[sheet] = [props["sheetId"],props["gridProperties"]["rowCount"]]
        grid = self.grids[sheet]
        if max(values)>grid[1]:
            extra=max(1000,max(values)-grid[1])
            self.request("POST",base+":batchUpdate",json={"requests":[{"appendDimension":{"sheetId":grid[0],"dimension":"ROWS","length":extra}}]})
            grid[1]+=extra
        data=[{"range":f"'{TAB}'!A{n}:P{n}","values":[row]} for n,row in values.items()]
        # Remote edits or moved rows go to review. After a lost HTTP response,
        # an already-identical row is safe to replay. Trailing blanks are omitted by Sheets.
        params=[("ranges",item["range"]) for item in data]+[("valueRenderOption","UNFORMATTED_VALUE")]
        before=self.request("GET",base+"/values:batchGet",params=params)["valueRanges"]
        for n,cell in zip(values,before,strict=True):
            current=(cell.get("values") or [[]])[0]
            current=current+[""]*(len(HEADER)-len(current))
            expected=previous[n]+[""]*(len(HEADER)-len(previous[n]))
            if current!=expected and current!=values[n]:
                raise ValueError("Register has diverged. Review its row mapping and pending edit.")
        self.request("POST",base+"/values:batchUpdate",json={"valueInputOption":"RAW","data":data})


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database",type=Path)
    parser.add_argument("--limit",type=int,default=10)
    args=parser.parse_args()
    db_path=args.database.resolve()
    with open(str(db_path)+".cwr-sync.lock","a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        db=sqlite3.connect(db_path.as_uri()+"?mode=rw",uri=True)
        try:
            publisher=Sheets()
            pending=db.execute("""SELECT r.spreadsheet_id,q.scope,q.client_id,q.work_id FROM cwr_replica_queue q
                JOIN sheet_replicas r ON r.scope=q.scope AND (q.scope='master' OR r.cliente_id=q.client_id)
                WHERE q.version>q.applied_version ORDER BY q.version DESC,q.work_id,q.scope LIMIT ?""",(args.limit,)).fetchall()
            errors=set()
            for sheet,scope,client,work in pending:
                if sheet in errors:
                    continue
                try:
                    flush_one(db,sheet,scope,client,work,publisher)
                except Exception as exc:
                    errors.add(sheet)
                    print(f"{scope} {work}: {type(exc).__name__}; retry pending")
            if errors:
                raise SystemExit(1)
        finally:
            db.close()


if __name__=="__main__":
    main()
