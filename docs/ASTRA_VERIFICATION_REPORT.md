# OMA & ZAV · Dossier di Verifica Tecnica e Audit Indipendente per Astra

> **Aggiornamento dell’8 dicembre 2026.** Il dossier qui sotto conserva le dichiarazioni di OMA Master sul commit `4ab4317`. Per decidere il rilascio, leggere la [controverifica con correzioni, risultati e incarichi per OMA Master](ASTRA_FLOW_REVIEW.md). La workstation e la prova con Dischi Sotterranei hanno criteri di accettazione distinti.

- **Data emissione:** `2026-12-08` (Europe/Rome)
- **Redatto da:** `OMA Master` (*Dedicated Sovereign System Administrator · Omni Music Admin*)
- **Proprietario & Autorità Sovrana:** **Giacomo Zavattoni** (`glaucogaribaldi`)
- **Destinatario Audit:** **Astra** (Verificatore Indipendente)
- **Repository:** `glaucogaribaldi/omni-music-admin`
- **Branch di Rilascio & Allineamento:** `incubator/zav-agent-kit` (con PR verso `main`)
- **Host Applicativo Backend:** **Brody** (`100.106.15.28:8420` · Funnel HTTPS `https://brody.taila67f13.ts.net` · `oma.service`)
- **Host Web / Staging Pubblico:** **Aruba** (`https://www.pianodivino.com/OMA/` + reverse proxy autenticato `proxy.php`)

---

## 1. Perimetro dell'Intervento e Criticità Risolte (Fasi 1–4)

In seguito al Backtest Audit integrale sull'ecosistema **OMA + `.zav`**, sono state individuate e risolte in 4 fasi sequenziali tutte le criticità di sicurezza, persistenza database e disallineamento tra struttura backend/ZAV e Workstation GUI:

### Fase 1 — Hardening di Sicurezza & Trasporto
1. **Rimozione Credenziali Esposte nel DOM Pubblico (`frontend/index.html`, `frontend/app.js`, `frontend/distribution.js`):**
   - Eliminati tutti i pulsanti `setQuickLogin(...)` e qualsiasi credenziale/identità hardcoded dal codice HTML/JS pubblico.
   - Eliminato il fallback non autenticato `X-OMA-User` in `distribution.js` (inviato esclusivamente in presenza di sessione autenticata).
   - Introdotto ciclo completo di **`performLogout()`** (pulizia atomica di `localStorage`, cookie `oma_session`, cache Blob audio/cover e stato UI).
2. **Blindatura Reverse Proxy (`frontend/proxy.php`):**
   - **Anti-SSRF & Anti-Path-Traversal:** validazione rigorosa del parametro `__ep` (prefisso obbligatorio `/api/`, regex whitelist `^/api/[A-Za-z0-9_./-]+`, blocco `..`, `//`, CRLF/null-byte e redirect disabilitati → `HTTP 400 INVALID_PROXY_ENDPOINT`).
   - **Verifica Certificato TLS Attiva:** abilitati `CURLOPT_SSL_VERIFYPEER = true` e `CURLOPT_SSL_VERIFYHOST = 2` verso `https://brody.taila67f13.ts.net`.
   - **Supporto Upload Binari & Streaming Range:** preservato il `Content-Type` originale nelle richieste `POST` (sbloccando gli upload binari `POST /api/media` per cover JPEG e master WAV/FLAC) e inoltrati gli header `Content-Range`, `Accept-Ranges`, `Content-Disposition`, `X-Package-SHA256`, `X-Payload-SHA256`.
3. **Unificazione CORS (`backend/server.py`):**
   - Centralizzato `send_cors_headers()` su risposte JSON, preflight `OPTIONS`, streaming audio (`200` / `206 Partial Content`), artwork e download pacchetti ZIP/CWR.

### Fase 2 — Consolidamento Sottosistema ZAV, Migrazione Schema v4 & API REST
1. **Promozione Sottosistema Canonico `backend/zav/`:**
   - Promossi da `experiments/zav/` a `backend/zav/` tutti i moduli delle Fasi 2–8 (`adapters.py`, `packager.py`, `agreements.py`, `disputes.py`, `ledger_settlement.py`, `nft_attestation.py`, `decoder_workstation.py`, `draft.py`, `mandates.py`, `agreement-forms.en.json`) con key-store Ed25519 persistente (`0600`) e shim di retrocompatibilità in `experiments/zav/`.
   - Rimossi i file orfani non tracciati e reso `experiments/zav/test_zav.py` eseguibile direttamente dalla radice del repository.
2. **Bonifica Integrità Relazionale & Migrazione `oma_stage_v3.db` a Schema v4 (`backend/zav_model.sql`):**
   - Riparate in transazione atomica tutte le **1.083** violazioni `PRAGMA foreign_key_check` preesistenti (`recordings.artista_id = ''` sul catalogo pilota `C-00007 Dischi Sotterranei`), censendo i 134 artisti in `subjects` e ricollegandoli senza alterare alcun metadato o conteggio.
   - Applicato `backend/zav_model.sql` completo (**12 tabelle ZAV attive**): `package_snapshots`, `zav_package_artifacts`, `agreements`, `right_grants`, `right_ledger_events`, `zav_reachability_consents`, `zav_dispute_cases`, `zav_dispute_proposals`, `zav_dispute_messages`, `zav_adjustment_instructions`, `zav_ledger_rectifications`, `zav_nft_attestations`.
   - Esito post-migrazione verificato sia in locale sia su **Brody**: `PRAGMA user_version = 4`, **`foreign_key_check = 0 errori`**, `integrity_check = ok`, conteggi invariati (`7` clienti, `13.083` registrazioni, `10.059` opere, `1.723` uscite, `2` righe royalty, `4` allocazioni, `5` utenti).
3. **Router REST Multi-Tenant Autenticato (`backend/zav_api.py` + `backend/server.py`):**
   - `GET /api/subjects`, `GET /api/catalogs`, `GET /api/youtube` (allineato a `account_ref`), metriche ZAV in `GET /api/overview`.
   - `POST /api/royalties/import` (ingestione CSV normalizzato `isrc,netto_eur` con idempotenza SHA-256).
   - `GET /api/zav/packages`, `POST /api/zav/packages/emit` (doppia validazione obbligatoria **DDEX ERN 4.3.2 XSD + CISAC CWR v2.2** prima della firma Ed25519 e cifratura AES-256-GCM per `.zav`, `.zavlight`, `.zavdelta`), `GET /api/zav/packages/<id>/status`, `GET /api/zav/packages/<id>/<rev>/download`, `POST /api/zav/packages/inspect`, `POST /api/zav/packages/revoke` (riservato Global Admin).
   - `GET /api/zav/forms`, `GET /api/zav/agreements`, `POST /api/zav/agreements` (`propose`, `update_terms`, `accept`, `register_historical`, `grant_right`, `mint_nft`, `verify_nft`), `GET /api/zav/territories`.
   - `GET /api/zav/disputes`, `POST /api/zav/disputes` (`consent`, `open`, `message`, `propose`, `approve` esclusivamente unanime, `reject`, `apply_adjustment`).

### Fase 3 — Allineamento Strutturale 1:1 della Workstation GUI (`frontend/`)
1. **Riparazione Sintassi JS & Rimozione Endpoint "Fantasma":**
   - Corretto un `SyntaxError` preesistente alla riga 390 di `frontend/distribution.js` (`node --check` ora `0` errori su `app.js` e `distribution.js`).
   - Rimossi i finti pulsanti `triggerSpotifySync` (`/api/sync/spotify`) e `triggerYouTubeSync` (`/api/sync/youtube`) che mascheravano risposte `404`.
2. **Workstation a 8 Sezioni Allineata 1:1 col Backend:**
   - **Overview:** 8 metriche live cliccabili (inclusi *ZAV Revisions*, *ZAV Agreements*, *Open Disputes*, *ERC-5192 NFTs*) + riepilogo totali Ledger Royalty.
   - **Catalog (`Products`, `Recordings`, `Subjects`):** directory `Subjects` reale, upload RGB JPEG e master audio autenticati, player Waveform `Fail-Closed` e pulsante diretto `◈ Emit .zav Package`.
   - **Publishing (`Works`):** editor quote CWR a 5 cifre, **`Export CWR .V22`** (`POST /api/cwr/generate`) e **`Process CWR ACK`** (`POST /api/cwr/ack`).
   - **ZAV Packages (`Issued revisions`, `Workstation decoder`):** wizard emissione `.zav` / `.zavlight` / `.zavdelta` con visualizzazione ricevute doppia validazione, download binario verificato, revoca Global Admin e **Workstation Decoder** per verifica file locali `.zav` o revisioni server.
   - **Agreements (`Contracts (7 forms)`, `Territorial grants`, `Territorial map`, `NFT attestations`):** gestione completa dei 7 modelli contrattuali (`ROY`, `DST`, `LIC`, `OWN`, `PUB`, `SUB`, `NR`), registrazione storici con hash SHA-256, versioning `v1 → v2`, mappa territoriale interattiva (`IT, FR, BE, LU, DE, ES, GB, US, CH, AT, NL`) e minting/verifica **Soulbound NFT ERC-5192**.
   - **Disputes (`Neutral rooms`, `Ledger adjustments`):** stanze neutrali con isolamento chirurgico della quota contestata, chat di audit non traslativa, proposte versionate, consenso unanime obbligatorio e applicazione rettifiche retroattive al Ledger.
   - **Royalties (`Statements`, `Allocations`, `Beneficiaries`, `Split rules`):** banner di quadratura al centesimo, importazione CSV `isrc,netto_eur`, prospetti isolati per beneficiario e simulatore idempotenza/sospesi.
   - **Operations (`Approvals`, `Legacy contracts`, `Live calendar`, `Agent jobs`, `YouTube`):** gate di approvazione Global Admin vincolato a SHA-256 (`POST /api/approve`) e inventario canali YouTube reale da SQLite.

### Fase 4 — Deploy & Verifica Live (Brody + Aruba Staging)
- Installato `python3-cryptography 43.0.0` su **Brody** (affiancato a `lxml 6.2.1`, `Pillow`, `SQLite 3.46.1`).
- Migrato `oma_stage_v3.db` su Brody a `user_version = 4` (`0` errori FK) con backup integrale pre-migrazione in `/tmp/oma-brody-backup-20261208/` e riavviato `oma.service` (`active (running)`).
- Pubblicati su Aruba Staging (`/www.pianodivino.com/OMA/`) tramite upload atomico + verifica readback SHA-256 tutti i 5 artefatti frontend, con backup pre-deploy in `/tmp/oma-aruba-backup-20261208/`.

---

## 2. Impronte SHA-256 degli Artefatti Rilasciati

| File | Dimensione | SHA-256 | Stato Brody & Staging |
|---|---:|---|:---:|
| `frontend/index.html` | `6.731 B` | `7b68275418c3af0e5a9a026cca33ea7d4f61d4d2247aed86c4cc81b75fbb75b2` | Allineato |
| `frontend/app.js` | `112.949 B` | `eb0148e45c592f39d513f0598e7b6f399752ce8a23f8cd6d8c9acbdc7926a180` | Allineato |
| `frontend/distribution.js` | `36.468 B` | `4216aa07fcb440624edc4a4925972cc3e445b9100235e722273721794e201c35` | Allineato |
| `frontend/proxy.php` | `4.650 B` | `ceb85fc80c6d86f434fc448349e40b639afbfca547bd07a5aea0ee0d71a8b46c` | Allineato |
| `frontend/urban.css` | `22.957 B` | `bcbce8a6a54a14bdf672aad3df266554c49cb992dadc92ffa180ccec646e7355` | Allineato |
| `backend/server.py` | `58.051 B` | `bd4f80617eb0ff1a2fcabe260051f1ad4502fa587b70df5dca2c56e995172e91` | Allineato |
| `backend/zav_api.py` | `67.286 B` | `ad98cfecdae07899a28af8ff771748800404946e33e4373f3d2c468fdd129be5` | Allineato |
| `backend/zav_model.sql` | `9.822 B` | `b7eafbf5b3aa1533748cb4b27bee245517f0fa021db78668d6ae36ec1826be1c` | Allineato |

---

## 3. Matrice di Classificazione Rigorosa (Criterio `oma-verifica`)

Ogni capacità è classificata distinguendo tra **Test Locale**, **Host Brody (`100.106.15.28:8420`)** e **Sito Staging (`https://www.pianodivino.com/OMA/`)**:

| Area / Requisito | Classificazione | Evidenza, File e Riscontro |
|---|:---:|---|
| **Autenticazione HMAC-SHA256 + PBKDF2 (100k iter.) & Zero Credenziali nel DOM** | **VERIFICATO** | `backend/auth.py`, `frontend/index.html`, `tests/test_security_hardening.py` (`Proof 1–7`). Riscontro HTTP `401 AUTH_REQUIRED` sia su Brody sia via `pianodivino.com/OMA/proxy.php`; zero occorrenze di `setQuickLogin` o password nel sorgente HTML live. |
| **Isolamento Multi-Tenant (`HTTP 403`)** | **VERIFICATO** | `backend/server.py`, `backend/zav_api.py`, `tests/test_http_integration.py` (`test_live_http_4`, `test_live_http_6`). Un operatore `C-00001` riceve `403` tentando lettura/scrittura/download `.zav` o media su `C-00002`. |
| **Hardening `proxy.php` (Anti-SSRF, TLS Peer Verify, Upload Binari & Range)** | **VERIFICATO** | `frontend/proxy.php`, `Proof 8`. Probe live su `https://www.pianodivino.com/OMA/proxy.php?__ep=/etc/passwd` e `/api/../config/...` restituisce `HTTP 400 INVALID_PROXY_ENDPOINT`; round-trip autenticato TLS Aruba → Brody Funnel restituisce `HTTP 200`. |
| **Migrazione Catalogo & Schema v4 ZAV (`user_version=4`, `0` FK errors)** | **VERIFICATO** | `backend/migrate_catalog.py`, `backend/zav_model.sql`, `tests/test_backtest_bt02.py`. Verificato su `oma_stage_v3.db` live su Brody (`13.083` rec, `10.059` works, `1.723` releases, `7` clienti, `fk_errors=0`, `integrity=ok`). |
| **Catalogo Relazionale (Opera senza ISWC, Cover, Medley, Master Condiviso)** | **VERIFICATO** | `backend/publishing.py`, `tests/test_catalog.py`, `tests/test_backtest_bt02.py` (`R-00001`/`R-09001` → `O-00001`, medley `R-00100`, master condiviso `U-00001`+`U-01201`, `O-00005` senza ISWC). |
| **CISAC CWR v2.2 (Record a Larghezza Fissa, Quote 5 Cifre & Quarantena ACK)** | **VERIFICATO** | `backend/cwr_engine.py`, `tests/test_cwr_v22.py`, `test_live_http_5`. Lunghezze record CISAC (`HDR=89`, `NWR=115`, `SPU=110`, `SPT=95`, `SWR=112`, `SWT=95`, `GRH/GRT/TRL=80`) e quarantena atomica ACK malformati/cross-tenant. |
| **Doppia Validazione ERN 4.3.2 XSD + CWR v2.2 & Packager `.zav` / `.zavlight` / `.zavdelta`** | **VERIFICATO** | `backend/zav/adapters.py`, `backend/zav/packager.py`, `schemas/ddex-432/release-notification.xsd`, `tests/test_backtest_bt03.py`, `bt04.py`, `test_live_http_6`. Firma Ed25519 + cifratura AES-256-GCM; `.zavdelta` verificato con `0 byte` di master audio; revoca chiave/revisione testata via HTTP. |
| **Workstation Decoder & Teardown Chiavi su Perdita Rete / Scadenza Delega** | **VERIFICATO** | `backend/zav/decoder_workstation.py`, `frontend/app.js` (*Workstation decoder*), `tests/test_backtest_bt08.py`. Apertura scheda pubblica `< 0.25 ms`; purge immediato chiavi volatili su disconnessione. |
| **7 Modelli Contrattuali ZAV, Sub-Quote Matematiche & Mappa Territoriale** | **VERIFICATO** | `backend/zav/agreements.py`, `backend/zav/agreement-forms.en.json`, `tests/test_backtest_bt05.py`, `test_live_http_7`. Modifica termini `v1 → v2` invalida firme precedenti; conflitti esclusivi bloccati (`409`); mappa territoriale `FR/BE/IT/LU` verificata via HTTP. |
| **Stanze di Contestazione Neutrali & Rettifiche Retroattive Ledger** | **VERIFICATO** | `backend/zav/disputes.py`, `backend/zav/ledger_settlement.py`, `tests/test_backtest_bt06.py`, `bt07.py`, `test_live_http_8`. Isolamento chirurgico (es. 10% sospeso, 90% operativo), divieto chiusura unilaterale, quadratura `100 EUR → 90 + 6 + 4` con replay idempotente. |
| **Motore Royalty Master (145,00 € / 55,00 €) & Importazione CSV Normalizzata** | **VERIFICATO** | `backend/royalty_engine.py`, `backend/import_statement.py`, `POST /api/royalties/import`, `tests/test_catalog.py`, `test_live_http_8`. Quadratura esatta al centesimo (`scarto 0,00 EUR`) e idempotenza SHA-256. |
| **Gate Sovrano Global Admin Vincolato a SHA-256** | **VERIFICATO** | `backend/server.py` (`/api/approve`, `/api/ern-test`, `/api/cwr/generate`), `tests/test_catalog.py`. Qualsiasi invio non-test senza snapshot SHA-256 firmato da `is_global_admin=1` viene respinto con `403 ADMIN_APPROVAL_GATE_LOCKED`. |
| **Attestazioni Soulbound NFT ERC-5192 & Billing Gateway Iniziatore** | **SIMULATO (Sandbox Locale Deterministica)** | `backend/zav/nft_attestation.py` (`MockEvmContract` chain `1337` con `ERC-5192 locked=True` e commitment `SHA256(ver\|\|doc\|\|terms\|\|salt)`), `ZavBillingService` (deduplica callback e singola fattura). Nessuna transazione inviata a mainnet/faucet esterni o PSP bancari reali. |
| **Replica Bidirezionale Live verso Fogli Google Sheets Esterni & Invio Reale a Enti (SIAE/DSP/INPS)** | **NON ATTIVATO PER VINCOLO DI SOVRANITÀ** | `backend/cwr_sync.py` e gli esportatori ERN/CWR sono presenti e testati localmente, ma per regola operativa nessun materiale viene trasmesso a collecting, DSP o enti esterni senza configurazione credenziali dedicate e approvazione puntuale di Giacomo Zavattoni. |

---

## 4. Comandi Ripetibili di Collaudo per Astra

Astra può rieseguire in autonomia l'intera batteria di verifica (**112 test totali: 101 suite principale + 11 suite laboratorio ZAV**, oltre al controllo sintattico JS e ai probe HTTP live):

```bash
# 1. Suite completa Backend, Migrazione, Sicurezza, HTTP Live e Backtest BT02–BT09 (101 test)
python3 -B -m unittest discover -s tests -v

# 2. Suite Laboratorio Formato .zavdraft & Proiezione Mandati (11 test)
python3 -B -m unittest experiments/zav/test_zav.py -v

# 3. Verifica Sintassi JavaScript Frontend (0 errori)
node --check frontend/app.js && node --check frontend/distribution.js

# 4. Probe Live Anti-SSRF & Fail-Closed Auth su Staging Pubblico e Brody
curl -i "https://www.pianodivino.com/OMA/proxy.php?__ep=/etc/passwd"        # Atteso: HTTP 400 INVALID_PROXY_ENDPOINT
curl -i "https://www.pianodivino.com/OMA/proxy.php?__ep=/api/overview"      # Atteso: HTTP 401 AUTH_REQUIRED
curl -i "http://100.106.15.28:8420/api/overview"                            # Atteso: HTTP 401 AUTH_REQUIRED
```

---

## 5. Dichiarazione di Conformità dei Vincoli di Sovranità (`OMA Master`)

Confermo che durante l'intero ciclo di audit, consolidamento, migrazione e deploy:
1. Nessun contratto è stato firmato per conto delle parti e nessuna quota editoriale o fonografica esistente è stata alterata arbitrariamente.
2. Il gate di doppia validazione **DDEX ERN 4.3.2 + CISAC CWR v2.2** è attivo in modalità `Fail-Closed` prima di ogni firma di pacchetti `.zav`.
3. Nessuna stanza di contestazione può essere chiusa unilateralmente dall'infrastruttura o da agenti AI.
4. Ogni invio esterno e chiusura definitiva resta vincolato all'autorità esclusiva di **Giacomo Zavattoni**.
