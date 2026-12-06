# OMA · Omni Music Admin

> **Sovereign Music Administration Workstation & DDEX/CWR Royalty Engine**  
> Progettata per **Giacomo Zavattoni** · Eseguita su nodo **Brody** · Pubblicata live su [pianodivino.com/OMA](https://www.pianodivino.com/OMA/)

---

## Stato della revisione

La versione originale dimostra catalogo e riparti su dati sintetici. Le sezioni storiche sotto riportano le dichiarazioni della prima demo. Gli stati di archivio, consegna, firma, agibilità e monitoraggio del seed sono esempi. La lettura pubblica resta adatta esclusivamente a dati fittizi.

- [Proposta GUI navigabile](design/workstation.html) — scaricare il file e aprirlo nel browser. Anteprima inglese con dati sintetici e navigazione da prodotto a registrazione e opera.
- [Procedura OpenClaw](openclaw/skills/oma-verifica/SKILL.md) — incarichi, prove e criteri di verifica.
- Per una copia aggiornata del database esistente: `python3 backend/migrate_catalog.py data/oma.db /tmp/oma-staging.sqlite`. Scegliere una destinazione nuova. Il comando usa la backup API SQLite e verifica i vincoli prima della pubblicazione della copia. Per creare un nuovo seed usare `python3 backend/init_db.py --output /tmp/oma-nuovo.sqlite`.
- Test di regressione: `python3 -m unittest discover -s tests -v`. Per leggere la copia validata: `OMA_DB_PATH=/tmp/oma-staging.sqlite python3 backend/server.py`. La demo pubblica legge in sola lettura. Il salvataggio in staging è disponibile sulla copia migrata con OMA_STAGING_CLIENT. Consultare la procedura OpenClaw per la replica e il collaudo dei fogli privati.
- Importatore di staging: `python3 backend/import_statement.py /tmp/oma-staging.sqlite rendiconto.csv CAT-00001 Distributore account-test 2026-06`. CSV normalizzato con intestazione `isrc,netto_eur`, importi con punto decimale e competenza mensile. Il lotto conserva sorgente, posizione di riga e attribuzioni in centesimi. Prospetti multi-valuta, adattatori dei fornitori, storni post-chiusura e chiusure definitive richiedono il successivo ciclo di sviluppo.

## 🏛️ Architettura & Visione del Progetto

**OMA (Omni Music Admin)** è la piattaforma di amministrazione musicale ideata per gestire l'intero ciclo di vita del repertorio discografico ed editoriale:
- **Registrazioni & Distribuzione Digitale:** Standard **DDEX ERN 4.3** / ERN 3.8.2 e DSR.
- **Publishing & Depositi Editoriali:** Standard CISAC **Common Works Registration (CWR v2.2)** con quote PR, MR e SR per titolarità e incasso, in centesimi di punto percentuale e serializzazione a 5 caratteri (es. `05000`, `01667`).
- **Diritti Connessi:** Doppia vista indipendente **Produttori Fonografici (SCF)** e **Artisti Interpreti ed Esecutori AIE (NUOVO IMAIE)**.
- **Contratti & Live Booking:** Flussi di firma sequenziali (stile Documenso/DocuSign) e gestione pratiche di **agibilità INPS Spettacolo (ex ENPALS)**.
- **Motore Deterministo Royalty & Split:** Riconciliazione al centesimo dal rendiconto fornitore al prospetto del beneficiario (e percorso a ritroso).
- **Governance Globale:** Nessun invio esterno (DDEX, CWR, INPS) e nessuna chiusura di rendiconto parte senza approvazione esplicita dell'admin globale (**Giacomo Zavattoni**).

---

## 📂 Struttura della Repository

```
.
├── backend/
│   ├── init_db.py         # Ingestione catalogo sintetico, calcolo CWR e inizializzazione SQLite WAL
│   └── server.py          # Server HTTP/REST API con supporto multi-tenant, simulatore split e governance
├── frontend/
│   ├── index.html         # Workstation SPA (Player audio, breadcrumb guidato, statistiche, tabelle reattive)
│   ├── app.js             # Logica applicativa client-side, navigazione guidata, player synth, verificatore quote
│   └── proxy.php          # Reverse proxy same-origin per integrazione su server web Aruba / Apache / PHP
├── data/
│   ├── oma_doc.json       # Trascrizione integrale delle 9 schede del Piano Operativo OMA
│   ├── oma_sheet.json     # Dataset completo del Catalogo Sintetico di Collaudo OMA
│   └── oma.db             # Database SQLite WAL (12.000 ISRC, 9.000 opere, 18.000 quote, 1.320 uscite)
└── README.md
```

---

## 🧪 Prove di Accettazione Superate & Casi di Collaudo

Il sistema è stato collaudato sulla base dei test formali definiti nel **Piano Operativo OMA**:

| # | Caso di Collaudo | Oggetti Coinvolti | Specifica & Esito Atteso | Esito Verificato in OMA |
|---|---|---|---|:---:|
| **1** | **Incisione e Cover** | `R-00001` · `R-09001` → `O-00001` | Due ISRC diversi puntano alla stessa opera `O-00001` (*Seta del porto · 001*). La ricerca per titolo presenta entrambe le registrazioni; aprendo la scheda opera si ritrovano entrambe. | ✅ **VERIFICATO** |
| **2** | **Medley** | `R-00100` → `O-00100` + `O-00106` | L'incisione `R-00100` interpreta due opere distinte. Nei ricavi master l'ISRC identifica un solo master: la presenza di due opere non raddoppia l'importo. | ✅ **VERIFICATO** |
| **3** | **Riutilizzo Master** | `R-00001` → `U-00001` (Album) + `U-01201` (Singolo) | Lo stesso master ISRC compare sia nell'album sia nel singolo con posizioni distinte in tracklist, preservando l'integrità del master univoco. | ✅ **VERIFICATO** |
| **4** | **ISWC in Attesa & CWR** | `O-00005` (`REP-00005`) · Quote `12/24` | `O-00005` mantiene il codice locale di repertorio con ISWC vuoto senza bloccare il catalogo. Le quote `12/24` generano `05000` (50.00%) e `4/24` genera `01667` (16.67%). | ✅ **VERIFICATO** |
| **5** | **Riparto Royalty (145€ / 55€)** | `L-00001` (100€) + `L-00002` (100€) | `R-00001` eredita la regola generale di catalogo `80/20` (80€ e 20€). `R-00007` applica l'eccezione brano `65/35` (65€ e 35€). Totale periodo: **145,00 € a Beneficiario A, 55,00 € a Beneficiario B**. | ✅ **VERIFICATO** |
| **6** | **Isolamento Multi-Tenant** | `C-00002` tenta di accedere a `R-00001` (`C-00001`) | Un utente con perimetro cliente attivo non può visualizzare né interrogare oggetti di altri clienti. L'API risponde con `HTTP 403 TENANT_ISOLATION_BLOCK`. | ✅ **VERIFICATO** |

---

## 📐 Certificazione Matematica Split Engine (145,00 € e 55,00 €)

Sul dataset di prova `Ricavi di prova` del catalogo `CAT-00001` (`C-00001 · Etichetta Demo 1`, competenza `2026-06`):

```
L-00001: ISRC ZZTST2600001 (R-00001) | Base: 100,00 EUR | Regola Generale CAT-00001 (80/20)
  ├── Beneficiario A: 100,00 × 80% =  80,00 EUR
  └── Beneficiario B: 100,00 × 20% =  20,00 EUR

L-00002: ISRC ZZTST2600007 (R-00007) | Base: 100,00 EUR | Eccezione Brano REG-00007 (65/35)
  ├── Beneficiario A: 100,00 × 65% =  65,00 EUR
  └── Beneficiario B: 100,00 × 35% =  35,00 EUR

TOTALI DI PERIODO (Quadratura perfetta su 200,00 EUR, scarto 0,00 EUR):
  ★ Beneficiario A:  80,00 + 65,00 = 145,00 EUR
  ★ Beneficiario B:  20,00 + 35,00 =  55,00 EUR
```

---

## 🚀 Istruzioni di Avvio Locale

### Prerequisiti
- Python 3.10+
- Browser moderno

### Esecuzione
```bash
# 1. Clonare il repository
git clone https://github.com/glaucogaribaldi/omni-music-admin.git
cd omni-music-admin

# 2. Inizializzare il database da catalogo sintetico (se necessario ricrearlo)
# Il database sintetico è già incluso. Per una nuova copia usare --output.

# 3. Avviare il server backend & static frontend
OMA_PORT=8420 python3 backend/server.py
```

Aprire il browser su:
```
http://localhost:8420/
```

---

## 🛡️ Governance & Ruoli
- **Admin Globale:** Giacomo Zavattoni (`glaucogaribaldi`).
- **Approvazioni Riservate:** Invii esterni DDEX/CWR, chiusura definitiva dei rendiconti di royalty, attivazione pratiche INPS agibilità e trasmissione buste contrattuali.
