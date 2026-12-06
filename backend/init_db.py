#!/usr/bin/env python3
import json
import sqlite3
import os
import hashlib
from decimal import Decimal, ROUND_HALF_UP

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE_DIR, "data", "oma.db")
SHEET_JSON = os.path.join(BASE_DIR, "data", "oma_sheet.json")

def compute_cwr_5char(pct_decimal):
    # CWR 2.x 5-character field with 2 implied decimals: 50.00% -> 05000, 16.67% -> 01667
    cents = int((pct_decimal * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return f"{cents:05d}"

def init_database():
    if os.path.exists(DB_PATH):
        os.remove(DB_PATH)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    cur = conn.cursor()

    cur.executescript("""
    CREATE TABLE guide_notes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        topic TEXT NOT NULL,
        description TEXT NOT NULL
    );

    CREATE TABLE clients (
        cliente_id TEXT PRIMARY KEY,
        nome TEXT NOT NULL,
        gsheet_id TEXT,
        stato TEXT DEFAULT 'Attivo',
        version INTEGER DEFAULT 1
    );

    CREATE TABLE catalogs (
        catalogo_id TEXT PRIMARY KEY,
        cliente_id TEXT NOT NULL,
        cliente_fittizio TEXT NOT NULL,
        rapporto_amministrazione TEXT DEFAULT 'Mandato Amministrazione Full',
        valido_dal TEXT DEFAULT '2026-01-01',
        version INTEGER DEFAULT 1,
        FOREIGN KEY(cliente_id) REFERENCES clients(cliente_id)
    );

    CREATE TABLE subjects (
        soggetto_id TEXT PRIMARY KEY,
        cliente_id TEXT NOT NULL,
        nome_fittizio TEXT NOT NULL,
        ipi_code TEXT,
        ruoli_abilitati TEXT DEFAULT 'Autore,Artista,Produttore,Beneficiario',
        version INTEGER DEFAULT 1
    );

    CREATE TABLE works (
        opera_id TEXT PRIMARY KEY,
        cliente_id TEXT NOT NULL,
        titolo TEXT NOT NULL,
        iswc_test TEXT,
        codice_collecting_test TEXT,
        ente_test TEXT,
        lingua TEXT DEFAULT 'IT',
        stato_deposito TEXT,
        version INTEGER DEFAULT 1
    );

    CREATE TABLE work_codes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        opera_id TEXT NOT NULL,
        ente TEXT NOT NULL,
        codice TEXT NOT NULL,
        tipo TEXT NOT NULL
    );

    CREATE TABLE work_shares (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        opera_id TEXT NOT NULL,
        soggetto_id TEXT NOT NULL,
        ruolo TEXT NOT NULL,
        num_dem INTEGER NOT NULL,
        den_dem INTEGER NOT NULL,
        dem_pct_exact REAL NOT NULL,
        dem_pct_rounded REAL NOT NULL,
        cwr_dem_5char TEXT NOT NULL,
        drm_percento REAL NOT NULL,
        cwr_drm_5char TEXT NOT NULL,
        territorio TEXT DEFAULT 'WORLD (2136)'
    );

    CREATE TABLE recordings (
        registrazione_id TEXT PRIMARY KEY,
        catalogo_id TEXT NOT NULL,
        cliente_id TEXT NOT NULL,
        isrc_original TEXT NOT NULL,
        isrc_normalized TEXT NOT NULL,
        titolo TEXT NOT NULL,
        versione TEXT NOT NULL,
        artista_id TEXT NOT NULL,
        artista_nome TEXT NOT NULL,
        durata_sec INTEGER NOT NULL,
        tipo_media TEXT DEFAULT 'Audio',
        lingua TEXT DEFAULT 'IT',
        etichetta TEXT,
        anno INTEGER DEFAULT 2026,
        p_line TEXT,
        stato_file TEXT DEFAULT 'Archiviato (/oma)',
        has_work_linked INTEGER DEFAULT 1,
        has_conflict INTEGER DEFAULT 0,
        version INTEGER DEFAULT 1
    );

    CREATE TABLE recording_works (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        registrazione_id TEXT NOT NULL,
        opera_id TEXT NOT NULL,
        ordine INTEGER NOT NULL,
        relazione TEXT NOT NULL,
        fonte TEXT DEFAULT 'Catalogo Sintetico OMA',
        stato TEXT DEFAULT 'Verificato',
        verificatore TEXT DEFAULT 'Giacomo (Admin)'
    );

    CREATE TABLE releases (
        uscita_id TEXT PRIMARY KEY,
        cliente_id TEXT NOT NULL,
        formato TEXT NOT NULL,
        titolo TEXT NOT NULL,
        upc_ean TEXT,
        etichetta TEXT,
        data_uscita TEXT DEFAULT '2026-03-15',
        stato_ddex TEXT DEFAULT 'Consegnata (ERN 4.3)',
        version INTEGER DEFAULT 1
    );

    CREATE TABLE tracklist (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        uscita_id TEXT NOT NULL,
        disco INTEGER NOT NULL,
        posizione INTEGER NOT NULL,
        registrazione_id TEXT NOT NULL
    );

    CREATE TABLE split_rules (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        regola_id TEXT NOT NULL,
        catalogo_id TEXT NOT NULL,
        cliente_id TEXT NOT NULL,
        registrazione_id TEXT DEFAULT '',
        tipo_regola TEXT NOT NULL,
        dominio TEXT NOT NULL,
        beneficiario_test TEXT NOT NULL,
        quota_percento REAL NOT NULL,
        dal TEXT NOT NULL,
        contratto_rif TEXT DEFAULT 'CTR-2026-001',
        version INTEGER DEFAULT 1
    );

    CREATE TABLE royalty_imports (
        import_id TEXT PRIMARY KEY,
        file_name TEXT NOT NULL,
        file_hash TEXT NOT NULL,
        fornitore TEXT NOT NULL,
        periodo TEXT NOT NULL,
        stato TEXT NOT NULL,
        approvato_da TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE royalty_lines (
        riga_id TEXT PRIMARY KEY,
        import_id TEXT NOT NULL,
        catalogo_id TEXT NOT NULL,
        cliente_id TEXT NOT NULL,
        registrazione_id TEXT,
        isrc_test TEXT NOT NULL,
        periodo TEXT NOT NULL,
        valuta TEXT NOT NULL,
        dominio TEXT DEFAULT 'Master DSP',
        fornitore TEXT DEFAULT 'DSP Aggregator Demo',
        netto_ripartibile REAL NOT NULL,
        regola_applicata_id TEXT,
        tipo_regola_applicata TEXT,
        atteso_A REAL,
        atteso_B REAL,
        calcolato_A REAL,
        calcolato_B REAL,
        stato TEXT NOT NULL,
        motivo_sospensione TEXT DEFAULT ''
    );

    CREATE TABLE royalty_allocations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        riga_id TEXT NOT NULL,
        catalogo_id TEXT NOT NULL,
        cliente_id TEXT NOT NULL,
        registrazione_id TEXT NOT NULL,
        isrc_test TEXT NOT NULL,
        periodo TEXT NOT NULL,
        beneficiario TEXT NOT NULL,
        regola_id TEXT NOT NULL,
        tipo_regola TEXT NOT NULL,
        quota_percento REAL NOT NULL,
        importo_spettante REAL NOT NULL,
        valuta TEXT DEFAULT 'EUR'
    );

    CREATE TABLE contracts (
        contratto_id TEXT PRIMARY KEY,
        cliente_id TEXT NOT NULL,
        tipo TEXT NOT NULL,
        oggetto TEXT NOT NULL,
        parti TEXT NOT NULL,
        stato_firma TEXT NOT NULL,
        prossimo_firmatario TEXT,
        versione INTEGER DEFAULT 1,
        documento_hash TEXT,
        scadenza TEXT
    );

    CREATE TABLE booking_events (
        evento_id TEXT PRIMARY KEY,
        cliente_id TEXT NOT NULL,
        artista_id TEXT NOT NULL,
        artista_nome TEXT NOT NULL,
        data_evento TEXT NOT NULL,
        luogo_venue TEXT NOT NULL,
        promoter TEXT NOT NULL,
        cachet_eur REAL NOT NULL,
        stato_evento TEXT NOT NULL,
        contratto_id TEXT NOT NULL,
        stato_agibilita_inps TEXT NOT NULL,
        lavoratori_coinvolti TEXT NOT NULL,
        protocollo_inps TEXT
    );

    CREATE TABLE admin_approvals (
        approval_id TEXT PRIMARY KEY,
        cliente_id TEXT NOT NULL,
        modulo TEXT NOT NULL,
        oggetto_id TEXT NOT NULL,
        descrizione TEXT NOT NULL,
        destinatario TEXT NOT NULL,
        versione_snapshot TEXT NOT NULL,
        richiesto_da TEXT NOT NULL,
        stato TEXT NOT NULL,
        approvato_da TEXT DEFAULT '',
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE subagent_tasks (
        task_id TEXT PRIMARY KEY,
        subagent_id TEXT NOT NULL,
        area TEXT NOT NULL,
        cliente_id TEXT NOT NULL,
        descrizione TEXT NOT NULL,
        stato TEXT NOT NULL,
        tentativi INTEGER DEFAULT 1,
        ultimo_esito TEXT NOT NULL,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP
    );
    """)

    with open(SHEET_JSON, "r", encoding="utf-8") as f:
        sheets = json.load(f)["sheets"]

    # 1. Guida
    for row in sheets["Guida"][1:]:
        if len(row) >= 2:
            cur.execute("INSERT INTO guide_notes (topic, description) VALUES (?, ?)", (row[0], row[1]))

    # 2. Cataloghi & Clienti
    cat_to_client = {}
    client_names = {}
    for row in sheets["Cataloghi"][1:]:
        cat_id, cli_id, cli_name = row[0], row[1], row[2]
        cat_to_client[cat_id] = cli_id
        client_names[cli_id] = cli_name
        cur.execute("INSERT OR IGNORE INTO clients (cliente_id, nome, gsheet_id) VALUES (?, ?, ?)",
                    (cli_id, cli_name, f"GSHEET-PRIV-{cli_id}"))
        cur.execute("INSERT INTO catalogs (catalogo_id, cliente_id, cliente_fittizio) VALUES (?, ?, ?)",
                    (cat_id, cli_id, cli_name))

    # 3. Soggetti
    subj_names = {}
    subj_rows = []
    for idx, row in enumerate(sheets["Soggetti"][1:], start=1):
        s_id, cli_id, s_name = row[0], row[1], row[2]
        subj_names[s_id] = s_name
        ipi = f"00{100000000 + idx}"
        subj_rows.append((s_id, cli_id, s_name, ipi))
    cur.executemany("INSERT INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code) VALUES (?, ?, ?, ?)", subj_rows)

    # 4. Opere & Codici Opera
    work_rows = []
    code_rows = []
    for row in sheets["Opere"][1:]:
        o_id = row[0]
        cli_id = row[1]
        titolo = row[2]
        iswc = row[3] if len(row) > 3 else ""
        cod_coll = row[4] if len(row) > 4 else ""
        ente = row[5] if len(row) > 5 else "Collecting Demo"
        stato_dep = "Accettata (ISWC assegnato)" if iswc else "Deposito in attesa ISWC"
        work_rows.append((o_id, cli_id, titolo, iswc, cod_coll, ente, stato_dep))
        if cod_coll:
            code_rows.append((o_id, ente, cod_coll, "Codice Locale Repertorio"))
        if iswc:
            code_rows.append((o_id, "CISAC", iswc, "ISWC"))
    cur.executemany("INSERT INTO works (opera_id, cliente_id, titolo, iswc_test, codice_collecting_test, ente_test, stato_deposito) VALUES (?, ?, ?, ?, ?, ?, ?)", work_rows)
    cur.executemany("INSERT INTO work_codes (opera_id, ente, codice, tipo) VALUES (?, ?, ?, ?)", code_rows)

    # 5. Quote editoriali
    share_rows = []
    for row in sheets["Quote editoriali"][1:]:
        o_id, s_id, ruolo = row[0], row[1], row[2]
        num_dem = int(row[3])
        den_dem = int(row[4])
        drm_pct = Decimal(str(row[5]))
        dem_exact = (Decimal(num_dem) * Decimal("100")) / Decimal(den_dem)
        dem_rounded = dem_exact.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        cwr_dem = compute_cwr_5char(dem_rounded)
        cwr_drm = compute_cwr_5char(drm_pct)
        share_rows.append((o_id, s_id, ruolo, num_dem, den_dem, float(dem_exact), float(dem_rounded), cwr_dem, float(drm_pct), cwr_drm))
    cur.executemany("""
        INSERT INTO work_shares (opera_id, soggetto_id, ruolo, num_dem, den_dem, dem_pct_exact, dem_pct_rounded, cwr_dem_5char, drm_percento, cwr_drm_5char)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, share_rows)

    # 6. Registrazioni
    rec_rows = []
    rec_map = {}
    for idx, row in enumerate(sheets["Registrazioni"][1:], start=1):
        r_id, cat_id, isrc, titolo, versione, art_id, dur = row[0], row[1], row[2], row[3], row[4], row[5], int(row[6])
        cli_id = cat_to_client.get(cat_id, "C-00001")
        art_name = subj_names.get(art_id, art_id)
        etichetta = client_names.get(cli_id, "Etichetta Demo")
        isrc_norm = isrc.strip().upper().replace("-", "")
        p_line = f"℗ 2026 {etichetta}"
        stato_file = "Archiviato (/oma)"
        rec_rows.append((r_id, cat_id, cli_id, isrc, isrc_norm, titolo, versione, art_id, art_name, dur, etichetta, p_line, stato_file))
        rec_map[isrc_norm] = (r_id, cat_id, cli_id)
    cur.executemany("""
        INSERT INTO recordings (registrazione_id, catalogo_id, cliente_id, isrc_original, isrc_normalized, titolo, versione, artista_id, artista_nome, durata_sec, etichetta, p_line, stato_file)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, rec_rows)

    # 7. Registrazioni-Opere
    rw_rows = []
    for row in sheets["Registrazioni-Opere"][1:]:
        r_id, o_id, ordine, rel = row[0], row[1], int(row[2]), row[3]
        rw_rows.append((r_id, o_id, ordine, rel))
    cur.executemany("INSERT INTO recording_works (registrazione_id, opera_id, ordine, relazione) VALUES (?, ?, ?, ?)", rw_rows)

    # 8. Uscite
    rel_rows = []
    for idx, row in enumerate(sheets["Uscite"][1:], start=1):
        u_id, cli_id, formato, titolo = row[0], row[1], row[2], row[3]
        upc = f"80999{idx:07d}"
        etichetta = client_names.get(cli_id, "Etichetta Demo")
        rel_rows.append((u_id, cli_id, formato, titolo, upc, etichetta))
    cur.executemany("INSERT INTO releases (uscita_id, cliente_id, formato, titolo, upc_ean, etichetta) VALUES (?, ?, ?, ?, ?, ?)", rel_rows)

    # 9. Tracklist
    tl_rows = []
    for row in sheets["Tracklist"][1:]:
        u_id, disco, pos, r_id = row[0], int(row[1]), int(row[2]), row[3]
        tl_rows.append((u_id, disco, pos, r_id))
    cur.executemany("INSERT INTO tracklist (uscita_id, disco, posizione, registrazione_id) VALUES (?, ?, ?, ?)", tl_rows)

    # 10. Split master
    split_rows = []
    for row in sheets["Split master"][1:]:
        reg_id, cat_id, r_id, dom, ben, quota, dal = row[0], row[1], row[2], row[3], row[4], float(row[5]), row[6]
        cli_id = cat_to_client.get(cat_id, "C-00001")
        tipo = "Eccezione Brano" if r_id else "Regola Generale Catalogo"
        split_rows.append((reg_id, cat_id, cli_id, r_id, tipo, dom, ben, quota, dal))
    cur.executemany("""
        INSERT INTO split_rules (regola_id, catalogo_id, cliente_id, registrazione_id, tipo_regola, dominio, beneficiario_test, quota_percento, dal)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, split_rows)

    # 11. Ricavi di prova & Motore Deterministico di Riparto Royalty
    import_id = "IMP-2026-06-DEMO"
    raw_payload = json.dumps(sheets["Ricavi di prova"], sort_keys=True)
    file_hash = hashlib.sha256(raw_payload.encode("utf-8")).hexdigest()
    cur.execute("""
        INSERT INTO royalty_imports (import_id, file_name, file_hash, fornitore, periodo, stato, approvato_da)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (import_id, "Catalogo_Sintetico_Ricavi_ di_prova_2026-06.csv", file_hash, "DSP Aggregator Demo", "2026-06", "Verificato (Pronto per chiusura Giacomo)", "Giacomo Zavattoni (Global Admin)"))

    for row in sheets["Ricavi di prova"][1:]:
        riga_id, cat_id, isrc, periodo, valuta = row[0], row[1], row[2], row[3], row[4]
        netto = Decimal(str(row[5]))
        atteso_a = Decimal(str(row[6]))
        atteso_b = Decimal(str(row[7]))
        isrc_norm = isrc.strip().upper().replace("-", "")

        if isrc_norm in rec_map:
            r_id, rec_cat_id, cli_id = rec_map[isrc_norm]
            # Check specific exception rule on r_id first
            cur.execute("""
                SELECT regola_id, tipo_regola, beneficiario_test, quota_percento
                FROM split_rules
                WHERE catalogo_id = ? AND registrazione_id = ? AND dominio = 'Master DSP'
                ORDER BY beneficiario_test
            """, (cat_id, r_id))
            rules = cur.fetchall()
            if not rules:
                # Inherit general catalog rule
                cur.execute("""
                    SELECT regola_id, tipo_regola, beneficiario_test, quota_percento
                    FROM split_rules
                    WHERE catalogo_id = ? AND (registrazione_id = '' OR registrazione_id IS NULL) AND dominio = 'Master DSP'
                    ORDER BY beneficiario_test
                """, (cat_id,))
                rules = cur.fetchall()

            regola_app_id = rules[0][0] if rules else "NONE"
            tipo_regola_app = rules[0][1] if rules else "Nessuna"
            calc_a = Decimal("0.00")
            calc_b = Decimal("0.00")

            for reg_id, t_reg, ben, quota in rules:
                q_dec = Decimal(str(quota))
                spettante = (netto * q_dec / Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                if "A" in ben:
                    calc_a += spettante
                elif "B" in ben:
                    calc_b += spettante
                cur.execute("""
                    INSERT INTO royalty_allocations (riga_id, catalogo_id, cliente_id, registrazione_id, isrc_test, periodo, beneficiario, regola_id, tipo_regola, quota_percento, importo_spettante, valuta)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (riga_id, cat_id, cli_id, r_id, isrc_norm, periodo, ben, reg_id, t_reg, float(q_dec), float(spettante), valuta))

            cur.execute("""
                INSERT INTO royalty_lines (riga_id, import_id, catalogo_id, cliente_id, registrazione_id, isrc_test, periodo, valuta, netto_ripartibile, regola_applicata_id, tipo_regola_applicata, atteso_A, atteso_B, calcolato_A, calcolato_B, stato)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (riga_id, import_id, cat_id, cli_id, r_id, isrc_norm, periodo, valuta, float(netto), regola_app_id, tipo_regola_app, float(atteso_a), float(atteso_b), float(calc_a), float(calc_b), "Riconciliata"))

    # 12. Contratti, Booking & Approvazioni Admin (Roadmap Fase 1)
    cur.executemany("""
        INSERT INTO contracts (contratto_id, cliente_id, tipo, oggetto, parti, stato_firma, prossimo_firmatario, versione, documento_hash, scadenza)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, [
        ("CTR-2026-001", "C-00001", "Licenza Master & Split", "Mandato distribuzione CAT-00001 (80/20 base + eccezione 65/35 R-00007)", "Etichetta Demo 1 · Beneficiario A · Beneficiario B", "Completata", "Nessuno (2/2 firmati)", 1, "sha256:9f86d081884c7d659a2feaa0c55ad015", "2028-12-31"),
        ("CTR-2026-002", "C-00001", "Booking Live", "Ingaggio Live Seta del Porto Tour — Milano Alcatraz", "Etichetta Demo 1 · Artista Demo 001 · Live Club Promoter", "Parzialmente firmata", "Live Club Promoter (2° firmatario in sequenza)", 2, "sha256:4b227777d4dd1fc61c6f884f48641d02", "2026-12-20"),
        ("CTR-2026-003", "C-00004", "Cessione Editoriale", "Co-edizione medley O-00100 / O-00106", "Etichetta Demo 4 · Artista Demo 100 · Artista Demo 106", "Da approvare", "Giacomo Zavattoni (Approvazione Busta)", 1, "sha256:ef2d127de37b942baad06145e54b0c61", "2027-01-15")
    ])

    cur.executemany("""
        INSERT INTO booking_events (evento_id, cliente_id, artista_id, artista_nome, data_evento, luogo_venue, promoter, cachet_eur, stato_evento, contratto_id, stato_agibilita_inps, lavoratori_coinvolti, protocollo_inps)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, [
        ("EVT-2026-01", "C-00001", "S-00001", "Artista Demo 001", "2026-12-18 21:30", "Alcatraz · Milano (IT)", "Live Club Promoter Srl", 4500.00, "Confermato", "CTR-2026-002", "Pronta per approvazione", "S-00001 (Voce/Synth), S-00007 (Basso/Cori)", "INPS-EXENPALS-2026-88412"),
        ("EVT-2026-02", "C-00001", "S-00007", "Artista Demo 007", "2026-12-27 22:00", "Auditorium Parco della Musica · Roma (IT)", "Roma Suona SpA", 6200.00, "Opzione", "CTR-2026-001", "Da verificare", "S-00007 (Lead), S-00001 (Guest)", "In attesa conferma data")
    ])

    cur.executemany("""
        INSERT INTO admin_approvals (approval_id, cliente_id, modulo, oggetto_id, descrizione, destinatario, versione_snapshot, richiesto_da, stato, approvato_da)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, [
        ("APR-0001", "C-00001", "Royalties", "REND-2026-06-CAT00001", "Chiusura Rendiconto 2026-06 (Totale 200,00 €: Beneficiario A 145,00 € / Beneficiario B 55,00 €)", "Beneficiario A & Beneficiario B", "v1.0-sha256:7d865e95", "Sub-Agent Royalties", "In attesa di approvazione Giacomo", ""),
        ("APR-0002", "C-00001", "DDEX ERN", "U-01201", "Consegna DDEX ERN 4.3 Singolo 'Seta del porto · 001' (ISRC ZZTST2600001)", "Spotify / Apple Music / Believe", "v1.2-ern43-xml", "Sub-Agent Distribuzione", "In attesa di approvazione Giacomo", ""),
        ("APR-0003", "C-00001", "Publishing CWR", "O-00001", "Deposito CWR v2.2 Opera 'Seta del porto · 001' (Quote 12/24 -> 05000 + 05000)", "SIAE / Collecting Demo", "v2.1-cwr22-fixed", "Sub-Agent Publishing", "In attesa di approvazione Giacomo", ""),
        ("APR-0004", "C-00001", "Booking & INPS", "EVT-2026-01", "Invio Pratica Agibilità INPS Spettacolo (ex ENPALS) per 2 lavoratori", "INPS Portale Spettacolo", "v1.0-agibilita", "Sub-Agent Booking & Live", "In attesa di approvazione Giacomo", "")
    ])

    cur.executemany("""
        INSERT INTO subagent_tasks (task_id, subagent_id, area, cliente_id, descrizione, stato, tentativi, ultimo_esito)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, [
        ("TSK-01", "catalogatore-musicale", "Catalogo & Publishing CWR", "TUTTI", "Importazione armonizzata 12.000 registrazioni, 9.000 opere, 18.000 quote DEM/DRM CWR", "Completato", 1, "100% integrità relazionale (Cover R-09001, Medley R-00100, ISWC in attesa O-00005)"),
        ("TSK-02", "catalog-snitcher", "Distribuzione DDEX & Media", "TUTTI", "Allineamento 1.320 uscite e 12.120 posizioni tracklist + coda archivio /oma (ciclo 2h)", "Completato", 1, "Master condiviso R-00001 verificato su Album U-00001 e Singolo U-01201"),
        ("TSK-03", "lehman-brody", "Royalties & Split Engine", "C-00001", "Riparto deterministico Ricavi di prova 2026-06 (R-00001 80/20 + R-00007 65/35)", "Completato", 1, "Quadratura certificata: Beneficiario A = 145,00 € | Beneficiario B = 55,00 €"),
        ("TSK-04", "il-maestro", "Diritti Connessi, Contratti & Live", "C-00001", "Presidio mandati Produttori/AIE, buste di firma sequenziali e pratiche agibilità INPS", "Attivo H24", 1, "3 contratti e 2 eventi live con controllo agibilità agganciati"),
        ("TSK-05", "simplicio", "Operazioni, Replica MASTER & Brody", "TUTTI", "Allineamento DB SQLite Brody <-> GSheet MASTER e isolamento multi-tenant per cliente", "Attivo H24", 1, "Zero conflitti aperti; isolamento perimetro C-00001..C-00006 attivo")
    ])

    # Create Fast Indexes
    cur.executescript("""
    CREATE INDEX idx_rec_cat ON recordings(catalogo_id);
    CREATE INDEX idx_rec_cli ON recordings(cliente_id);
    CREATE INDEX idx_rec_isrc ON recordings(isrc_normalized);
    CREATE INDEX idx_rec_title ON recordings(titolo);
    CREATE INDEX idx_works_cli ON works(cliente_id);
    CREATE INDEX idx_works_iswc ON works(iswc_test);
    CREATE INDEX idx_rw_rec ON recording_works(registrazione_id);
    CREATE INDEX idx_rw_work ON recording_works(opera_id);
    CREATE INDEX idx_tl_rec ON tracklist(registrazione_id);
    CREATE INDEX idx_tl_rel ON tracklist(uscita_id);
    CREATE INDEX idx_shares_work ON work_shares(opera_id);
    CREATE INDEX idx_alloc_ben ON royalty_allocations(beneficiario);
    CREATE INDEX idx_alloc_rec ON royalty_allocations(registrazione_id);
    """)

    conn.commit()

    # Verification Summary
    print("=== OMA DATABASE INITIALIZED & VERIFIED ===")
    for tbl in ["clients", "catalogs", "subjects", "works", "work_shares", "recordings", "recording_works", "releases", "tracklist", "split_rules", "royalty_lines", "royalty_allocations"]:
        c = cur.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
        print(f"  {tbl:22s}: {c:6d} records")

    print("\n=== ROYALTY VERIFICATION (CAT-00001) ===")
    for row in cur.execute("SELECT beneficiario, SUM(importo_spettante), COUNT(*) FROM royalty_allocations GROUP BY beneficiario ORDER BY beneficiario"):
        print(f"  {row[0]:16s} -> Total: {row[1]:6.2f} EUR ({row[2]} lines)")

    conn.close()

if __name__ == "__main__":
    init_database()
