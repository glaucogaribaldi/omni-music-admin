"""Import a normalized monthly EUR DSP statement on a migrated staging copy."""
import argparse
import csv
from datetime import date
from decimal import Decimal
import hashlib
import io
from pathlib import Path
import sqlite3
from uuid import uuid4

from royalty_engine import post_master_line


def ingest(db, source, catalog, provider, account, period):
    date.fromisoformat(period + "-01")
    raw = Path(source).read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    conn = sqlite3.connect(Path(db).resolve().as_uri() + "?mode=rw", uri=True)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("PRAGMA user_version").fetchone()[0] not in (1, 2, 3, 4, 5, 6, 7, 8, 9):
            raise ValueError("È richiesta una copia migrata")
        result = conn.execute("SELECT cliente_id FROM catalogs WHERE catalogo_id=?", (catalog,)).fetchone()
        if result is None:
            raise ValueError("Catalogo sconosciuto")
        client = result[0]
        old = conn.execute("""SELECT import_id,period FROM source_statements WHERE
            cliente_id=? AND catalogo_id=? AND provider=? AND provider_account=? AND sha256=?""",
            (client, catalog, provider, account, digest)).fetchone()
        if old:
            if old[1] != period:
                raise ValueError("File già registrato con un'altra competenza")
            return old[0]
        batch = "IMP-" + uuid4().hex
        conn.execute("""INSERT INTO royalty_imports (import_id,file_name,file_hash,fornitore,periodo,stato)
            VALUES (?,?,?,?,?,'Aperto')""", (batch, Path(source).name, digest, provider, period))
        conn.execute("INSERT INTO source_statements VALUES (?,?,?,?,?,?,?,?,?)",
                     (batch,client,catalog,account,provider,digest,period,"EUR",raw))
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""))
        if reader.fieldnames != ["isrc","netto_eur"]:
            raise ValueError("Intestazione richiesta: isrc,netto_eur")
        count = 0
        for number, row in enumerate(reader, 2):
            if None in row or not row["netto_eur"]:
                raise ValueError(f"Riga CSV incompleta: {number}")
            amount = Decimal(row["netto_eur"])
            if not amount.is_finite() or amount*100 != (amount*100).to_integral_value():
                raise ValueError(f"Importo EUR non valido alla riga {number}")
            line = f"{batch}-{number}"
            post_master_line(conn, (line,catalog,row["isrc"],period,"EUR",amount), batch, {catalog:client}, provider)
            conn.execute("INSERT INTO statement_rows VALUES (?,?,?,?)", (batch,number,line,int(amount*100)))
            for ben, value in conn.execute(
                    "SELECT beneficiario,importo_spettante FROM royalty_allocations WHERE riga_id=?", (line,)):
                conn.execute("INSERT INTO statement_parts VALUES (?,?,?)", (line,ben,int(Decimal(str(value))*100)))
            count += 1
        if not count:
            raise ValueError("Rendiconto vuoto")
        conn.commit()
        return batch
    finally:
        conn.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("database","csv","catalogo","fornitore","account","periodo"):
        p.add_argument(name)
    args = p.parse_args()
    print(ingest(args.database,args.csv,args.catalogo,args.fornitore,args.account,args.periodo))
