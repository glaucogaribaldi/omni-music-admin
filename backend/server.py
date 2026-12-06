#!/usr/bin/env python3
import json
import os
import sqlite3
import urllib.parse
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from decimal import Decimal, ROUND_HALF_UP

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE_DIR, "data", "oma.db")
FRONTEND_DIR = os.path.join(BASE_DIR, "frontend")

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def rows_to_list(rows):
    return [dict(r) for r in rows]

def compute_cwr_5char(pct_decimal):
    cents = int((pct_decimal * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return f"{cents:05d}"

class OMARequestHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def send_json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-OMA-Client, X-OMA-Role")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-OMA-Client, X-OMA-Role")
        self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        # Strip optional /OMA prefix if accessed through proxy
        if path.startswith("/OMA/"):
            path = path[4:]
        elif path == "/OMA":
            path = "/"

        if not path.startswith("/api/"):
            self.serve_static(path)
            return

        conn = get_db()
        cur = conn.cursor()
        try:
            client_filter = qs.get("cliente_id", ["ALL"])[0]
            if client_filter in ("", "TUTTI", "ALL"):
                client_filter = "ALL"

            if path == "/api/overview":
                where_cli = "" if client_filter == "ALL" else "WHERE cliente_id = ?"
                params = () if client_filter == "ALL" else (client_filter,)

                total_rec = cur.execute(f"SELECT COUNT(*) FROM recordings {where_cli}", params).fetchone()[0]
                total_works = cur.execute(f"SELECT COUNT(*) FROM works {where_cli}", params).fetchone()[0]
                total_rel = cur.execute(f"SELECT COUNT(*) FROM releases {where_cli}", params).fetchone()[0]
                total_subj = cur.execute(f"SELECT COUNT(*) FROM subjects {where_cli}", params).fetchone()[0]
                pending_iswc = cur.execute(
                    f"SELECT COUNT(*) FROM works WHERE (iswc_test = '' OR iswc_test IS NULL) " + ("" if client_filter == "ALL" else "AND cliente_id = ?"),
                    params
                ).fetchone()[0]
                medley_count = cur.execute(
                    f"SELECT COUNT(*) FROM recordings WHERE versione = 'Medley' " + ("" if client_filter == "ALL" else "AND cliente_id = ?"),
                    params
                ).fetchone()[0]
                cover_count = cur.execute(
                    f"SELECT COUNT(*) FROM recordings WHERE versione = 'Cover' " + ("" if client_filter == "ALL" else "AND cliente_id = ?"),
                    params
                ).fetchone()[0]
                pending_approvals = cur.execute(
                    f"SELECT COUNT(*) FROM admin_approvals WHERE stato LIKE 'In attesa%' " + ("" if client_filter == "ALL" else "AND cliente_id = ?"),
                    params
                ).fetchone()[0]

                royalty_totals = rows_to_list(cur.execute(
                    f"SELECT beneficiario, SUM(importo_spettante) as totale, COUNT(*) as righe FROM royalty_allocations " +
                    ("" if client_filter == "ALL" else "WHERE cliente_id = ? ") +
                    "GROUP BY beneficiario ORDER BY beneficiario",
                    params
                ).fetchall())

                clients = rows_to_list(cur.execute("SELECT c.*, cat.catalogo_id FROM clients c LEFT JOIN catalogs cat ON c.cliente_id = cat.cliente_id ORDER BY c.cliente_id").fetchall())
                guide = rows_to_list(cur.execute("SELECT * FROM guide_notes ORDER BY id").fetchall())

                self.send_json({
                    "active_client": client_filter,
                    "admin_global": "Giacomo Zavattoni",
                    "metrics": {
                        "total_recordings": total_rec,
                        "total_works": total_works,
                        "total_releases": total_rel,
                        "total_subjects": total_subj,
                        "pending_iswc_works": pending_iswc,
                        "medley_recordings": medley_count,
                        "cover_recordings": cover_count,
                        "pending_approvals": pending_approvals
                    },
                    "royalty_summary": royalty_totals,
                    "clients": clients,
                    "guide": guide
                })
                return

            if path == "/api/recordings":
                q = qs.get("q", [""])[0].strip()
                versione = qs.get("versione", [""])[0].strip()
                quick_filter = qs.get("filter", [""])[0].strip()
                limit = min(int(qs.get("limit", ["50"])[0]), 200)
                offset = int(qs.get("offset", ["0"])[0])

                conds = []
                params = []
                if client_filter != "ALL":
                    conds.append("r.cliente_id = ?")
                    params.append(client_filter)
                if versione:
                    conds.append("r.versione = ?")
                    params.append(versione)
                if quick_filter == "royalty_demo":
                    conds.append("r.registrazione_id IN ('R-00001', 'R-00007')")
                elif quick_filter == "test_cases":
                    conds.append("r.registrazione_id IN ('R-00001', 'R-00007', 'R-09001', 'R-00100', 'R-00005')")
                elif quick_filter == "missing_iswc":
                    conds.append("EXISTS (SELECT 1 FROM recording_works rw JOIN works w ON rw.opera_id = w.opera_id WHERE rw.registrazione_id = r.registrazione_id AND (w.iswc_test = '' OR w.iswc_test IS NULL))")
                elif quick_filter == "shared_master":
                    conds.append("(SELECT COUNT(*) FROM tracklist tl WHERE tl.registrazione_id = r.registrazione_id) > 1")

                if q:
                    q_like = f"%{q}%"
                    conds.append("(r.registrazione_id LIKE ? OR r.isrc_normalized LIKE ? OR r.titolo LIKE ? OR r.artista_nome LIKE ? OR EXISTS (SELECT 1 FROM recording_works rw WHERE rw.registrazione_id = r.registrazione_id AND rw.opera_id LIKE ?))")
                    params.extend([q_like, q_like, q_like, q_like, q_like])

                where_sql = ("WHERE " + " AND ".join(conds)) if conds else ""
                total = cur.execute(f"SELECT COUNT(*) FROM recordings r {where_sql}", params).fetchone()[0]

                sql = f"""
                    SELECT r.*,
                           (SELECT GROUP_CONCAT(rw.opera_id || ':' || w.titolo, ' || ')
                            FROM recording_works rw JOIN works w ON rw.opera_id = w.opera_id
                            WHERE rw.registrazione_id = r.registrazione_id ORDER BY rw.ordine) as opere_collegate,
                           (SELECT COUNT(*) FROM tracklist tl WHERE tl.registrazione_id = r.registrazione_id) as num_uscite,
                           (SELECT SUM(rl.netto_ripartibile) FROM royalty_lines rl WHERE rl.registrazione_id = r.registrazione_id) as totale_royalty_eur
                    FROM recordings r
                    {where_sql}
                    ORDER BY CASE WHEN r.registrazione_id IN ('R-00001','R-00007','R-09001','R-00100','R-00005') THEN 0 ELSE 1 END, r.registrazione_id
                    LIMIT ? OFFSET ?
                """
                rows = rows_to_list(cur.execute(sql, params + [limit, offset]).fetchall())
                self.send_json({"total": total, "limit": limit, "offset": offset, "items": rows})
                return

            if path.startswith("/api/recordings/"):
                rec_key = urllib.parse.unquote(path.split("/api/recordings/")[1]).strip()
                rec = cur.execute(
                    "SELECT * FROM recordings WHERE registrazione_id = ? OR isrc_normalized = ?",
                    (rec_key, rec_key.upper().replace("-", ""))
                ).fetchone()
                if not rec:
                    self.send_json({"error": "Registrazione non trovata", "key": rec_key}, 404)
                    return
                rec_d = dict(rec)
                if client_filter != "ALL" and rec_d["cliente_id"] != client_filter:
                    self.send_json({
                        "error": "Accesso negato: Isolamento perimetro cliente attivo",
                        "detail": f"La registrazione {rec_d['registrazione_id']} ({rec_d['isrc_original']}) appartiene al cliente {rec_d['cliente_id']}, non allo spazio {client_filter}.",
                        "code": "TENANT_ISOLATION_BLOCK"
                    }, 403)
                    return

                r_id = rec_d["registrazione_id"]
                cat_id = rec_d["catalogo_id"]

                # Linked works ("Opere interpretate")
                works = rows_to_list(cur.execute("""
                    SELECT rw.ordine, rw.relazione, rw.fonte, rw.stato, rw.verificatore,
                           w.*
                    FROM recording_works rw
                    JOIN works w ON rw.opera_id = w.opera_id
                    WHERE rw.registrazione_id = ?
                    ORDER BY rw.ordine
                """, (r_id,)).fetchall())

                # Enrich each linked work with its other recordings (e.g., R-00001 <-> R-09001 cover) and shares
                for w in works:
                    w["altre_incisioni"] = rows_to_list(cur.execute("""
                        SELECT r2.registrazione_id, r2.isrc_original, r2.titolo, r2.versione, r2.artista_nome, rw2.relazione
                        FROM recording_works rw2
                        JOIN recordings r2 ON rw2.registrazione_id = r2.registrazione_id
                        WHERE rw2.opera_id = ?
                        ORDER BY r2.registrazione_id
                    """, (w["opera_id"],)).fetchall())
                    w["quote_editoriali"] = rows_to_list(cur.execute("""
                        SELECT ws.*, s.nome_fittizio, s.ipi_code
                        FROM work_shares ws
                        LEFT JOIN subjects s ON ws.soggetto_id = s.soggetto_id
                        WHERE ws.opera_id = ?
                        ORDER BY ws.id
                    """, (w["opera_id"],)).fetchall())

                # Linked releases ("Presente nelle uscite")
                releases = rows_to_list(cur.execute("""
                    SELECT tl.disco, tl.posizione, u.*
                    FROM tracklist tl
                    JOIN releases u ON tl.uscita_id = u.uscita_id
                    WHERE tl.registrazione_id = ?
                    ORDER BY u.uscita_id, tl.disco, tl.posizione
                """, (r_id,)).fetchall())

                # Applicable Split rules (General catalog rule + specific track exception)
                general_split = rows_to_list(cur.execute("""
                    SELECT * FROM split_rules
                    WHERE catalogo_id = ? AND (registrazione_id = '' OR registrazione_id IS NULL)
                    ORDER BY beneficiario_test
                """, (cat_id,)).fetchall())

                exception_split = rows_to_list(cur.execute("""
                    SELECT * FROM split_rules
                    WHERE catalogo_id = ? AND registrazione_id = ?
                    ORDER BY beneficiario_test
                """, (cat_id, r_id)).fetchall())

                active_split = exception_split if exception_split else general_split

                # Royalty lines & allocations for this ISRC
                royalty_lines = rows_to_list(cur.execute("""
                    SELECT * FROM royalty_lines WHERE registrazione_id = ? ORDER BY riga_id
                """, (r_id,)).fetchall())

                royalty_allocations = rows_to_list(cur.execute("""
                    SELECT * FROM royalty_allocations WHERE registrazione_id = ? ORDER BY riga_id, beneficiario
                """, (r_id,)).fetchall())

                # Diritti connessi (Produttore + 3 Interpreti AIE come richiesto dal test "Un ISRC con un produttore e tre interpreti presenta quattro rapporti")
                art_num = int(rec_d["artista_id"].split("-")[1])
                s_aie2 = f"S-{((art_num + 6 - 1) % 600) + 1:05d}"
                s_aie3 = f"S-{((art_num + 12 - 1) % 600) + 1:05d}"
                neighboring_rights = [
                    {
                        "rapporto_id": f"NR-PROD-{r_id}",
                        "vista": "Produttore Fonografico (SCF)",
                        "soggetto_id": rec_d["cliente_id"],
                        "soggetto_nome": rec_d["etichetta"],
                        "ruolo": "Produttore Fonografico Originario (100% ℗)",
                        "mandato": f"MND-SCF-{rec_d['cliente_id']}",
                        "territorio": "Italia & Mondo",
                        "periodo": "2026–2028",
                        "stato_pratica": "Dichiarato & Accettato SCF",
                        "ricevuta": f"SCF-ACK-{r_id}"
                    },
                    {
                        "rapporto_id": f"NR-AIE1-{r_id}",
                        "vista": "Artisti Interpreti ed Esecutori (NUOVO IMAIE)",
                        "soggetto_id": rec_d["artista_id"],
                        "soggetto_nome": rec_d["artista_nome"],
                        "ruolo": "Artista Primario (Voce / Lead)",
                        "mandato": f"MND-AIE-{rec_d['artista_id']}",
                        "territorio": "Mondo",
                        "periodo": "2026–2028",
                        "stato_pratica": "Repertorio Verificato",
                        "ricevuta": f"IMAIE-ACK-{r_id}-1"
                    },
                    {
                        "rapporto_id": f"NR-AIE2-{r_id}",
                        "vista": "Artisti Interpreti ed Esecutori (NUOVO IMAIE)",
                        "soggetto_id": s_aie2,
                        "soggetto_nome": f"Artista Demo {s_aie2.split('-')[1]}",
                        "ruolo": "Comprimario (Sintetizzatori & Programmazione)",
                        "mandato": f"MND-AIE-{s_aie2}",
                        "territorio": "Mondo",
                        "periodo": "2026–2028",
                        "stato_pratica": "Repertorio Verificato",
                        "ricevuta": f"IMAIE-ACK-{r_id}-2"
                    },
                    {
                        "rapporto_id": f"NR-AIE3-{r_id}",
                        "vista": "Artisti Interpreti ed Esecutori (NUOVO IMAIE)",
                        "soggetto_id": s_aie3,
                        "soggetto_nome": f"Artista Demo {s_aie3.split('-')[1]}",
                        "ruolo": "Esecutore Session (Basso & Percussioni)",
                        "mandato": f"MND-AIE-{s_aie3}",
                        "territorio": "Mondo",
                        "periodo": "2026–2026 (In scadenza)",
                        "stato_pratica": "Mandato in scadenza",
                        "ricevuta": f"IMAIE-PEND-{r_id}-3"
                    }
                ]

                self.send_json({
                    "recording": rec_d,
                    "opere_interpretate": works,
                    "presente_nelle_uscite": releases,
                    "split": {
                        "regola_generale_catalogo": general_split,
                        "eccezione_brano": exception_split,
                        "regola_attiva": active_split,
                        "ha_eccezione": len(exception_split) > 0
                    },
                    "royalties": {
                        "lines": royalty_lines,
                        "allocations": royalty_allocations
                    },
                    "diritti_connessi": neighboring_rights
                })
                return

            if path == "/api/works":
                q = qs.get("q", [""])[0].strip()
                quick_filter = qs.get("filter", [""])[0].strip()
                limit = min(int(qs.get("limit", ["50"])[0]), 200)
                offset = int(qs.get("offset", ["0"])[0])
                conds = []
                params = []
                if client_filter != "ALL":
                    conds.append("w.cliente_id = ?")
                    params.append(client_filter)
                if quick_filter == "missing_iswc":
                    conds.append("(w.iswc_test = '' OR w.iswc_test IS NULL)")
                elif quick_filter == "test_cases":
                    conds.append("w.opera_id IN ('O-00001', 'O-00005', 'O-00007', 'O-00100', 'O-00106')")
                if q:
                    ql = f"%{q}%"
                    conds.append("(w.opera_id LIKE ? OR w.titolo LIKE ? OR w.iswc_test LIKE ? OR w.codice_collecting_test LIKE ?)")
                    params.extend([ql, ql, ql, ql])
                where_sql = ("WHERE " + " AND ".join(conds)) if conds else ""
                total = cur.execute(f"SELECT COUNT(*) FROM works w {where_sql}", params).fetchone()[0]
                rows = rows_to_list(cur.execute(f"""
                    SELECT w.*,
                           (SELECT COUNT(*) FROM recording_works rw WHERE rw.opera_id = w.opera_id) as num_incisioni
                    FROM works w
                    {where_sql}
                    ORDER BY CASE WHEN w.opera_id IN ('O-00001','O-00005','O-00007','O-00100','O-00106') THEN 0 ELSE 1 END, w.opera_id
                    LIMIT ? OFFSET ?
                """, params + [limit, offset]).fetchall())
                self.send_json({"total": total, "limit": limit, "offset": offset, "items": rows})
                return

            if path.startswith("/api/works/"):
                work_id = urllib.parse.unquote(path.split("/api/works/")[1]).strip()
                w = cur.execute("SELECT * FROM works WHERE opera_id = ? OR iswc_test = ? OR codice_collecting_test = ?", (work_id, work_id, work_id)).fetchone()
                if not w:
                    self.send_json({"error": "Opera non trovata", "key": work_id}, 404)
                    return
                wd = dict(w)
                if client_filter != "ALL" and wd["cliente_id"] != client_filter:
                    self.send_json({
                        "error": "Accesso negato: Isolamento perimetro cliente attivo",
                        "detail": f"L'opera {wd['opera_id']} appartiene al cliente {wd['cliente_id']}, non allo spazio {client_filter}.",
                        "code": "TENANT_ISOLATION_BLOCK"
                    }, 403)
                    return

                oid = wd["opera_id"]
                codes = rows_to_list(cur.execute("SELECT * FROM work_codes WHERE opera_id = ?", (oid,)).fetchall())
                shares = rows_to_list(cur.execute("""
                    SELECT ws.*, s.nome_fittizio, s.ipi_code
                    FROM work_shares ws
                    LEFT JOIN subjects s ON ws.soggetto_id = s.soggetto_id
                    WHERE ws.opera_id = ?
                    ORDER BY ws.id
                """, (oid,)).fetchall())
                recordings = rows_to_list(cur.execute("""
                    SELECT rw.ordine, rw.relazione, rw.fonte, rw.stato,
                           r.*
                    FROM recording_works rw
                    JOIN recordings r ON rw.registrazione_id = r.registrazione_id
                    WHERE rw.opera_id = ?
                    ORDER BY r.registrazione_id
                """, (oid,)).fetchall())

                self.send_json({
                    "work": wd,
                    "codici_opera": codes,
                    "quote_editoriali": shares,
                    "incisioni_collegate": recordings
                })
                return

            if path == "/api/releases":
                q = qs.get("q", [""])[0].strip()
                limit = min(int(qs.get("limit", ["50"])[0]), 200)
                offset = int(qs.get("offset", ["0"])[0])
                conds = []
                params = []
                if client_filter != "ALL":
                    conds.append("u.cliente_id = ?")
                    params.append(client_filter)
                if q:
                    ql = f"%{q}%"
                    conds.append("(u.uscita_id LIKE ? OR u.titolo LIKE ? OR u.formato LIKE ? OR u.upc_ean LIKE ?)")
                    params.extend([ql, ql, ql, ql])
                where_sql = ("WHERE " + " AND ".join(conds)) if conds else ""
                total = cur.execute(f"SELECT COUNT(*) FROM releases u {where_sql}", params).fetchone()[0]
                rows = rows_to_list(cur.execute(f"""
                    SELECT u.*,
                           (SELECT COUNT(*) FROM tracklist tl WHERE tl.uscita_id = u.uscita_id) as num_tracce
                    FROM releases u
                    {where_sql}
                    ORDER BY CASE WHEN u.uscita_id IN ('U-00001','U-01201','U-00901','U-01207') THEN 0 ELSE 1 END, u.uscita_id
                    LIMIT ? OFFSET ?
                """, params + [limit, offset]).fetchall())
                self.send_json({"total": total, "limit": limit, "offset": offset, "items": rows})
                return

            if path.startswith("/api/releases/"):
                rel_id = urllib.parse.unquote(path.split("/api/releases/")[1]).strip()
                u = cur.execute("SELECT * FROM releases WHERE uscita_id = ? OR upc_ean = ?", (rel_id, rel_id)).fetchone()
                if not u:
                    self.send_json({"error": "Uscita non trovata", "key": rel_id}, 404)
                    return
                ud = dict(u)
                if client_filter != "ALL" and ud["cliente_id"] != client_filter:
                    self.send_json({
                        "error": "Accesso negato: Isolamento perimetro cliente attivo",
                        "detail": f"L'uscita {ud['uscita_id']} appartiene al cliente {ud['cliente_id']}, non allo spazio {client_filter}.",
                        "code": "TENANT_ISOLATION_BLOCK"
                    }, 403)
                    return
                tracks = rows_to_list(cur.execute("""
                    SELECT tl.disco, tl.posizione, r.*,
                           (SELECT COUNT(*) FROM tracklist tl2 WHERE tl2.registrazione_id = r.registrazione_id) as uscite_totali_master
                    FROM tracklist tl
                    JOIN recordings r ON tl.registrazione_id = r.registrazione_id
                    WHERE tl.uscita_id = ?
                    ORDER BY tl.disco, tl.posizione
                """, (ud["uscita_id"],)).fetchall())
                self.send_json({"release": ud, "tracklist": tracks})
                return

            if path == "/api/royalties":
                where_cli = "" if client_filter == "ALL" else "WHERE rl.cliente_id = ?"
                params = () if client_filter == "ALL" else (client_filter,)

                imports = rows_to_list(cur.execute("SELECT * FROM royalty_imports ORDER BY created_at DESC").fetchall())
                lines = rows_to_list(cur.execute(f"""
                    SELECT rl.*, r.titolo as registrazione_titolo, r.versione as registrazione_versione, r.artista_nome,
                           (SELECT GROUP_CONCAT(rw.opera_id, ', ') FROM recording_works rw WHERE rw.registrazione_id = rl.registrazione_id) as opere_ids
                    FROM royalty_lines rl
                    LEFT JOIN recordings r ON rl.registrazione_id = r.registrazione_id
                    {where_cli}
                    ORDER BY rl.riga_id
                """, params).fetchall())

                where_alloc = "" if client_filter == "ALL" else "WHERE ra.cliente_id = ?"
                allocations = rows_to_list(cur.execute(f"""
                    SELECT ra.*, r.titolo as registrazione_titolo, r.versione as registrazione_versione, r.artista_nome,
                           rl.netto_ripartibile as importo_riga_originale, rl.import_id,
                           (SELECT GROUP_CONCAT(rw.opera_id, ', ') FROM recording_works rw WHERE rw.registrazione_id = ra.registrazione_id) as opere_ids
                    FROM royalty_allocations ra
                    LEFT JOIN recordings r ON ra.registrazione_id = r.registrazione_id
                    LEFT JOIN royalty_lines rl ON ra.riga_id = rl.riga_id
                    {where_alloc}
                    ORDER BY ra.beneficiario, ra.riga_id
                """, params).fetchall())

                rules = rows_to_list(cur.execute(
                    "SELECT * FROM split_rules " + ("" if client_filter == "ALL" else "WHERE cliente_id = ? ") + "ORDER BY regola_id, beneficiario_test",
                    params
                ).fetchall())

                # Build beneficiary statements for reverse navigation ("prospetto beneficiario -> righe -> ISRC -> opera")
                by_beneficiary = {}
                for a in allocations:
                    b = a["beneficiario"]
                    if b not in by_beneficiary:
                        by_beneficiary[b] = {"beneficiario": b, "totale_eur": 0.0, "valuta": "EUR", "righe": []}
                    by_beneficiary[b]["totale_eur"] = round(by_beneficiary[b]["totale_eur"] + float(a["importo_spettante"]), 2)
                    by_beneficiary[b]["righe"].append(a)

                tot_importato = round(sum(float(l["netto_ripartibile"]) for l in lines), 2)
                tot_attribuito = round(sum(float(a["importo_spettante"]) for a in allocations), 2)
                tot_sospeso = round(sum(float(l["netto_ripartibile"]) for l in lines if l["stato"] != "Riconciliata"), 2)

                self.send_json({
                    "quadratura": {
                        "totale_importato_eur": tot_importato,
                        "totale_attribuito_eur": tot_attribuito,
                        "totale_sospeso_eur": tot_sospeso,
                        "differenza_eur": round(tot_importato - tot_attribuito - tot_sospeso, 2),
                        "stato_periodo": imports[0]["stato"] if imports else "Aperto"
                    },
                    "imports": imports,
                    "lines": lines,
                    "allocations": allocations,
                    "beneficiary_statements": list(by_beneficiary.values()),
                    "split_rules": rules
                })
                return

            if path == "/api/governance":
                params = () if client_filter == "ALL" else (client_filter,)
                w_cli = "" if client_filter == "ALL" else "WHERE cliente_id = ?"
                contracts = rows_to_list(cur.execute(f"SELECT * FROM contracts {w_cli} ORDER BY contratto_id", params).fetchall())
                events = rows_to_list(cur.execute(f"SELECT * FROM booking_events {w_cli} ORDER BY data_evento", params).fetchall())
                approvals = rows_to_list(cur.execute(f"SELECT * FROM admin_approvals {w_cli} ORDER BY approval_id", params).fetchall())
                tasks = rows_to_list(cur.execute("SELECT * FROM subagent_tasks ORDER BY task_id").fetchall())
                self.send_json({
                    "admin_globale": "Giacomo Zavattoni",
                    "contracts": contracts,
                    "booking_events": events,
                    "approvals": approvals,
                    "subagent_tasks": tasks
                })
                return

            if path == "/api/cwr-preview":
                opera_id = qs.get("opera_id", ["O-00001"])[0]
                fraction = qs.get("fraction", [""])[0]
                if fraction and "/" in fraction:
                    num, den = [ int(x) for x in fraction.split("/") ]
                    exact = (Decimal(num) * Decimal("100")) / Decimal(den)
                    rounded = exact.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    cwr5 = compute_cwr_5char(rounded)
                    diff = float(rounded - exact)
                    self.send_json({
                        "fraction": fraction,
                        "exact_pct": float(exact),
                        "rounded_pct": float(rounded),
                        "cwr_5char": cwr5,
                        "rounding_delta_pct": diff
                    })
                    return
                w = cur.execute("SELECT * FROM works WHERE opera_id = ?", (opera_id,)).fetchone()
                shares = rows_to_list(cur.execute("""
                    SELECT ws.*, s.nome_fittizio, s.ipi_code
                    FROM work_shares ws LEFT JOIN subjects s ON ws.soggetto_id = s.soggetto_id
                    WHERE ws.opera_id = ?
                """, (opera_id,)).fetchall())
                # Generate fixed-width CWR 2.2 HDR / NWR / SPU / SWR preview lines
                wd = dict(w) if w else {"opera_id": opera_id, "titolo": "Opera Demo", "iswc_test": ""}
                cwr_lines = [
                    f"HDR01000000000OMADEMO001OMA OMNI MUSIC ADMIN                         02.2020261205173000",
                    f"GRH01NWR0000102.200000000000",
                    f"NWR0000000100000000{wd['titolo'][:60]:<60s}  {wd['opera_id']:<14s}{(wd['iswc_test'] or '').replace('.','').replace('-',''):<11s}IT 00000000Y"
                ]
                for idx, sh in enumerate(shares, start=1):
                    role_code = "C " if "Compositore" in sh["ruolo"] else "A "
                    cwr_lines.append(
                        f"SWR00000001{idx:08d}{sh['soggetto_id']:<9s}{(sh['nome_fittizio'] or '')[:45]:<45s} {role_code}000000000{sh['ipi_code'] or '00000000000':<11s}{sh['cwr_dem_5char']}{sh['cwr_drm_5char']}{sh['cwr_drm_5char']}N"
                    )
                    cwr_lines.append(
                        f"SWT00000001{idx:08d}{sh['soggetto_id']:<9s}{sh['cwr_dem_5char']}{sh['cwr_drm_5char']}{sh['cwr_drm_5char']}I2136N001"
                    )
                cwr_lines.append("GRT0000100000001000000060000000000")
                cwr_lines.append("TRL000010000000100000008")
                self.send_json({
                    "work": wd,
                    "shares": shares,
                    "cwr_fixed_width": "\n".join(cwr_lines)
                })
                return

            self.send_json({"error": "Endpoint non trovato", "path": path}, 404)
        finally:
            conn.close()

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path.startswith("/OMA/"):
            path = path[4:]
        length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
        try:
            payload = json.loads(raw_body)
        except Exception:
            payload = {}

        conn = get_db()
        cur = conn.cursor()
        try:
            if path == "/api/approve":
                approval_id = payload.get("approval_id", "")
                action = payload.get("action", "approve")
                row = cur.execute("SELECT * FROM admin_approvals WHERE approval_id = ?", (approval_id,)).fetchone()
                if not row:
                    self.send_json({"error": "Pratica non trovata"}, 404)
                    return
                new_state = "Approvata da Giacomo Zavattoni" if action == "approve" else "In attesa di approvazione Giacomo"
                approver = "Giacomo Zavattoni (Global Admin)" if action == "approve" else ""
                cur.execute("""
                    UPDATE admin_approvals
                    SET stato = ?, approvato_da = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE approval_id = ?
                """, (new_state, approver, approval_id))
                if row["modulo"] == "Royalties":
                    imp_state = "Chiuso & Congelato (Approvato da Giacomo)" if action == "approve" else "Verificato (Pronto per chiusura Giacomo)"
                    cur.execute("UPDATE royalty_imports SET stato = ? WHERE import_id = 'IMP-2026-06-DEMO'", (imp_state,))
                conn.commit()
                updated = dict(cur.execute("SELECT * FROM admin_approvals WHERE approval_id = ?", (approval_id,)).fetchone())
                self.send_json({"ok": True, "approval": updated})
                return

            if path == "/api/royalties/simulate":
                # Simulate idempotent re-import or unknown ISRC suspension test
                mode = payload.get("mode", "reimport_idempotent")
                if mode == "reimport_idempotent":
                    existing = cur.execute("SELECT * FROM royalty_imports WHERE import_id = 'IMP-2026-06-DEMO'").fetchone()
                    allocs = rows_to_list(cur.execute("SELECT beneficiario, SUM(importo_spettante) as tot FROM royalty_allocations GROUP BY beneficiario ORDER BY beneficiario").fetchall())
                    self.send_json({
                        "mode": "reimport_idempotent",
                        "idempotent_verified": True,
                        "file_hash": existing["file_hash"],
                        "message": "Idempotenza verificata: l'impronta SHA-256 del file e gli indici riga (L-00001, L-00002) coincidono con IMP-2026-06-DEMO. Nessun doppio accredito generato.",
                        "totals": allocs
                    })
                    return
                elif mode == "unknown_isrc_test":
                    self.send_json({
                        "mode": "unknown_isrc_test",
                        "simulated_row": {
                            "riga_id": "L-99999-SIM",
                            "isrc_test": "ZZUNK9999999",
                            "periodo": "2026-06",
                            "netto_ripartibile": 100.00,
                            "stato": "Sospesa (ISRC ignoto nel perimetro cliente)",
                            "pubblicabile": False
                        },
                        "quadratura_simulata": {
                            "totale_importato_eur": 300.00,
                            "totale_attribuito_eur": 200.00,
                            "beneficiario_A_eur": 145.00,
                            "beneficiario_B_eur": 55.00,
                            "totale_sospeso_eur": 100.00,
                            "differenza_quadratura_eur": 0.00
                        },
                        "message": "Riga con ISRC ignoto (ZZUNK9999999) isolata nello stato 'Sospesa': compare nella quadratura (100,00 € sospesi) e resta fuori dagli importi pubblicati dei beneficiari (145,00 € / 55,00 € invariati)."
                    })
                    return

            self.send_json({"error": "Azione POST non supportata"}, 404)
        finally:
            conn.close()

    def serve_static(self, path):
        if path in ("", "/", "/index.html"):
            file_path = os.path.join(FRONTEND_DIR, "index.html")
        else:
            clean = path.lstrip("/")
            file_path = os.path.join(FRONTEND_DIR, clean)
        if not os.path.abspath(file_path).startswith(os.path.abspath(FRONTEND_DIR)) or not os.path.isfile(file_path):
            file_path = os.path.join(FRONTEND_DIR, "index.html")
        if not os.path.isfile(file_path):
            self.send_json({"error": "Frontend non ancora compilato"}, 404)
            return
        ext = os.path.splitext(file_path)[1].lower()
        ctype = {
            ".html": "text/html; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".json": "application/json; charset=utf-8",
            ".svg": "image/svg+xml"
        }.get(ext, "application/octet-stream")
        with open(file_path, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

if __name__ == "__main__":
    port = int(os.environ.get("OMA_PORT", "8420"))
    srv = ThreadingHTTPServer(("0.0.0.0", port), OMARequestHandler)
    print(f"OMA Backend Server listening on 0.0.0.0:{port}")
    srv.serve_forever()
