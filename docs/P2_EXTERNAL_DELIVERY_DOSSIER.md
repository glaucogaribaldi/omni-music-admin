# OMA & ZAV · Dossier di Consegna Pilota Esterna e Pacchetto Decisionale (Blocco 8 · P2)

- **Data:** `2026-12-08` (Europe/Rome)
- **Redatto da:** `OMA Master`
- **Destinatario Decisionale:** **Giacomo Zavattoni** (`glaucogaribaldi` · Autorità Sovrana OMA)
- **Partner Pilota Target:** **Dischi Sotterranei Srl** (`C-00007`)
- **Branch di lavoro:** `incubator/zav-agent-kit` (nessuna modifica applicata ai servizi live su **Brody** o **Aruba**)
- **Versione Schema SQLite verificata:** `v10` (`PRAGMA user_version = 10`, zero violazioni `foreign_key_check`)

> **Dichiarazione di integrità della prova.** Tutte le verifiche riportate in questo dossier sono state eseguite localmente in ambiente isolato su copie migrate a Schema v10 del database e con **dati sintetici di collaudo** (master WAV 44,1 kHz generati localmente, copertine JPEG sintetiche, identificativi DPID/IPI di formato reale ma non registrati presso DDEX/CISAC, RPC EVM locale e sandbox di pagamento locale). Nessun segreto, nessuna chiave privata e nessun dato reale di terzi è incluso in questo documento. Le dipendenze live esterne ancora aperte sono elencate separatamente nella Sezione 5.

---

## 1. Sintesi Esecutiva e Registro Consolidato dei Blocchi 1–8

In esecuzione del mandato definito in [`docs/ASTRA_FLOW_REVIEW.md`](ASTRA_FLOW_REVIEW.md), tutti gli 8 blocchi (P0, P1, P2) sono stati implementati, testati con prove di accettazione e di rifiuto `fail-closed`, e consolidati sequenzialmente su `incubator/zav-agent-kit`:

| Blocco | Priorità | Commit SHA | Schema | Contenuto Verificato | Suite Dedicata |
|---|---|---|---:|---|---|
| Baseline | Audit | `b101e54` | v4 | Correzioni post-controverifica Astra: emissione Full/Light/Delta, integrità v2, accesso master e sess. media | `tests/test_http_integration.py` |
| **Blocco 1** | P0 · Migrazione e recupero | `e57754d` | v5 | Migrazione copiata con foto conteggi prima/dopo, censimento archivi, vault Scrypt+AES-GCM (`.omavault`), ripristino su host pulito, rollback v4, unità systemd/sudoers least-privilege | `tests/test_p0_migration_recovery.py` |
| **Blocco 2** | P0 · Aventi diritto e privati | `58f7f40` | v6 | Verifica soggetti, rappresentanze multiple per account (`X-OMA-Subject`), accesso `external_partner` senza `client_access`, deleghe/revoche territoriali, preview derivata separata dall'originale, soglia 13 tracce | `tests/test_p0_rightsholders_privacy.py` |
| **Blocco 3** | P0 · Contratti e contabilità | `c5dd4c9` | v7 | Deposito cifrato immutabile dei 7 modelli contrattuali (`ROY, DST, LIC, OWN, PUB, SUB, NR`), gateway unico `GET /api/zav/private/read`, contabilità 4 domini al centesimo con cambio split infraperiodo, storni, sospesi e riapertura saldi | `tests/test_p0_contracts_accounting.py` |
| **Blocco 4** | P0 · Cessione, mandato, controversie | `18e3654` | v8 | Validazione integrale grant vs mandato accettato (oggetto, quota, usi, territori, date, `can_subdelegate`), rifiuto versioni superate (`409`), scoperta partecipanti dai diritti, sospensione chirurgica, prove persistenti post-riavvio | `tests/test_p0_mandates_disputes.py` |
| **Blocco 5** | P1 · Pacchetto e destinazioni | `3b5557b` | v9 | Identità DPID/IPI/CISAC reali, crediti, copertine autorizzate, link DSP, 1 ISRC su 2 release (2 UPC → 1 master), import round-trip a zero duplicati ed esiti distinti XSD / CWR / accettazione partner | `tests/test_p1_package_destinations.py` |
| **Blocco 6** | P1 · Player e scala | `3ba6362` | v9 | Streaming cifrato/hash/Range a blocchi 256 KiB (`ZAVGCM1`), endpoint pubblici chiavi/stato/update, player CLI autonomo, packager macOS/Windows/Linux, benchmark album 10 tracce 40,38 MiB (heap picco ≤ 1,52 MiB) | `tests/test_p1_player_scale.py` |
| **Blocco 7** | P1 · NFT e addebiti | `f447438` | v10 | Separazione esplicita simulazione/testnet/sandbox, blocco mainnet (`403`), contratto Solidity `ERC-5192`, verificatore JSON-RPC 2.0 indipendente a OMA spento, addebiti idempotenti e webhook HMAC-SHA256 | `tests/test_p1_nft_billing.py` |
| **Blocco 8** | **P2 · Prova esterna e consegna** | *(commit corrente)* | **v10** | **Flusso pilota completo Dischi Sotterranei (`C-00007`) su HTTP loopback + player CLI autonomo: consegna anonima pubblica, consegna privata autorizzata, ricevuta partner, update R1→R2, contestazione/rettifica, matrice player e rifiuti fail-closed** | **`tests/test_p2_external_delivery.py`** |

---

## 2. Evidenze di Consegna Pilota per Dischi Sotterranei (`C-00007`)

La suite end-to-end [`tests/test_p2_external_delivery.py`](../tests/test_p2_external_delivery.py) esegue l'intero scenario pilota tra emittente **PianoDivino Edizioni Musicali Srl (`C-00001`)** e partner esterno **Dischi Sotterranei Srl (`C-00007`)** contro un server HTTP reale su loopback (`ThreadingHTTPServer` + `OMARequestHandler`) e invocando il player standalone `players/zav_player/zav_player.py` via sottoprocesso CLI.

### 2.1 Consegna Anonima Pubblica (`ZAV-PILOT-DS-PUB` · Light R1 → Delta R2)
- **Stato:** **VERIFICATO** (dati sintetici pilota, zero account, zero cookie/token).
- **Flusso esercitato:**
  1. Emissione revisione 1 (`light`) e revisione 2 (`delta`, 0 byte di master) con 2 release (`U-DS-SINGLE`, `U-DS-ALBUM`) e 3 ricevute PASS (2 DDEX ERN 4.3.2 XSD + 1 CISAC CWR v2.2).
  2. `GET /api/zav/public/keys` → `200 OK`: espone esclusivamente le chiavi pubbliche Ed25519 (zero `private_raw_b64`).
  3. `GET /api/zav/public/verify?sha256=<r1_sha>` → `200 OK`: conferma firma valida, non revocata, `revision=1`, `latest_revision=2`, `has_update=true`.
  4. `GET /api/zav/public/status?package_id=ZAV-PILOT-DS-PUB&client_revision=1` → `200 OK`: `status="update_available"`, `public_update_url="/api/zav/public/updates/ZAV-PILOT-DS-PUB/2"`.
  5. `GET /api/zav/public/updates/ZAV-PILOT-DS-PUB/2` con header `Range: bytes=0-255` → `206 Partial Content`, `Accept-Ranges: bytes`, `X-Package-SHA256` presente.
  6. **Player standalone CLI su supporto in sola lettura (`0o555` directory, `0o444` file):**
     - `zav_player.py install-keys --server <url>` installa `trusted_keys.json`.
     - `zav_player.py open <ro_file> --offline` verifica R1 offline in vista `public` (`is_signature_valid=true`, `revision=1`).
     - `zav_player.py open <ro_file> --server <url>` scarica e verifica Delta R2, salva in `managed_copies/` (`managed_copy_used=true`, `updated=true`, `revision=2`), lasciando inalterato il digest SHA-256 del file originale su supporto in sola lettura e confermando 0 file in `masters/`.

### 2.2 Consegna Privata Autorizzata (`ZAV-PILOT-DS-PRIV` · Full `.zav`)
- **Stato:** **VERIFICATO** (dati sintetici pilota, partner esterno autenticato senza membership generale `client_access` su `C-00001`).
- **Configurazione identità e metadati verificata nell'archivio cifrato:**
  - Mittente: `PIANODIVINO` · DPID `PADPIDA2026040101A` · IPI `00456789012` · ISNI `0000000123456789`.
  - Società collecting: `SIAE` · codice CISAC `044`.
  - Partner destinatario: `DISCHI-SOTTERRANEI` · DPID `PADPIDA2026040202B` · IPI `00987654321`.
  - Opera `W-DS-001` (*Faro di Mezzanotte*, ISWC `T9911223344`), registrazione `R-DS-MASTER` (ISRC `ITDS02600001`, master PCM WAV reale 44,1 kHz 16-bit stereo), 2 release condividenti lo stesso master (`U-DS-SINGLE` UPC `8059999000011` + `U-DS-ALBUM` UPC `8059999000028`), 3 crediti (`Composer`, `MixingEngineer`, `MasteringEngineer`), 2 copertine JPEG autorizzate esplicitamente, 3 link DSP (`Spotify`, `AppleMusic`, `YouTubeMusic`).
  - Verifica strutturale: esattamente **1 master cifrato** (`masters/R-DS-MASTER.wav.enc`) per **2 UPC distinti**, **2 ERN 4.3.2 XSD PASS** e **1 CWR v2.2 PASS**.
- **Accesso autenticato del partner esterno (`partner.ds@oma.internal`, `access_scope='external_partner'` in `C-00001`):**
  1. Download autenticato con ripresa HTTP `206 Partial Content` (`GET /api/zav/packages/ZAV-PILOT-DS-PRIV/1/download`, `Range: bytes=0-4095` + `bytes=4096-`), riassemblaggio e riscontro SHA-256 esatto con `X-Package-SHA256`.
  2. Lettura tramite **gateway unico online (`GET /api/zav/private/read`)**:
     - `resource_type=agreement_document&resource_id=AGR-DS-PILOT&version=1` → `200 OK`, recupero byte-esatto del PDF contrattuale cifrato (`X-Payload-SHA256` coincidente).
     - `resource_type=package_private&resource_id=ZAV-PILOT-DS-PRIV&version=1` → `200 OK`, sezione privata filtrata al solo perimetro `S-DS-PARTNER`.
     - `resource_type=statement_extract&resource_id=self&periodo=2026-06` → `200 OK`, estratto isolato al solo soggetto `S-DS-PARTNER` con impronta `extract_sha256`.
     - `resource_type=master_original&resource_id=R-DS-MASTER&territory=WORLDWIDE` → `200 OK`, master WAV lossless byte-esatto (autorizzato da delega documentata `download_original WORLDWIDE`).
  3. Decifratura a blocchi del master dall'archivio scaricato (`ZavPackager.stream_authorized_master`) → SHA-256 identico al master WAV originale.

### 2.3 Collegamenti Esercitati: Restituzione/Ricevuta, Aggiornamento e Rettifica

| Collegamento | Endpoint / Comando Esercitato | Esito Osservato |
|---|---|---|
| **Import round-trip nel tenant destinatario (`C-00007`)** | `POST /api/zav/packages/import` (1° invio + 2° replay) | 1° invio crea `1` opera, `1` registrazione, `2` release (2 UPC → 1 master), `1` grant (`xsd=PASS`, `cwr=PASS`, `partner_acceptance=pending`). 2° replay crea `0` e riusa tutto (**0 duplicati**). |
| **Restituzione esito e ricevuta partner** | `POST /api/zav/packages/partner-outcome` + `GET /api/zav/destinations` | Prima transizione `rejected` dimostra indipendenza da `xsd=PASS`/`cwr=PASS`; successiva transizione `accepted` persiste la ricevuta completa su `C-00007`. |
| **Aggiornamento revisione (R1 → R2)** | `POST /api/zav/packages/emit` (R2 `delta` su `ZAV-PILOT-DS-PRIV`) + `zav_player.py open ... --token ... --client C-00001` | Il player CLI del destinatario rileva R2 sul server, scarica/verifica firma e aggiorna atomically a `revision=2` (`updated=true`). |
| **Contestazione e rettifica contabile** | `POST /api/zav/disputes` (`consent` → `open` 10% su `W-DS-001` IT `2026-06`) → `POST /api/zav/accounting` (`post_line` 100,00 € → `90,00 €` allocati + `10,00 €` sospesi; `close_period`) → `disputes` (`propose` retroattiva 6%/4% → `approve` unanime) → `accounting` (`reopen_period`) → `disputes` (`apply_adjustment` vincolato) → `GET /api/zav/accounting/reconciliation` | Sospensione chirurgica applicata, periodo chiuso poi riaperto (`reopen_count=1`), rilascio `1000` centesimi (`released_cents=1000`), **`variance_cents=0`**, **`total_suspended_cents=0`**, `balanced_to_the_cent=true`. L'estratto `statement_extract` di `S-DS-PARTNER` passa esattamente da `3600` a `4000` centesimi. |

#### Struttura JSON Osservata della Ricevuta Partner (`GET /api/zav/destinations` · `C-00007`)

```json
{
  "cliente_id": "C-00007",
  "delivery_id": "DLV-BD41541755",
  "package_id": "ZAV-PILOT-DS-PRIV",
  "revision": 1,
  "recipient": "DISCHI-SOTTERRANEI",
  "xsd_status": "PASS",
  "xsd_diagnostics": "ERN-U-DS-ALBUM:PASS(Valid according to ERN 4.3.2 XMLSchema); ERN-U-DS-SINGLE:PASS(Valid according to ERN 4.3.2 XMLSchema)",
  "cwr_status": "PASS",
  "cwr_diagnostics": "CWR-ZAV-PILOT-DS-PRIV-R1:PASS(Valid CISAC CWR v2.2 (7 records))",
  "partner_status": "accepted",
  "partner_diagnostics": "Dischi Sotterranei pilot ingestion accepted (2 UPCs -> 1 master verified)",
  "reconstructed_summary": {
    "ern_messages_validated": 2,
    "cwr_messages_validated": 1,
    "distinct_isrcs": ["ITDS02600001"],
    "distinct_upcs": ["8059999000011", "8059999000028"],
    "unique_master_count": 1,
    "master_entries": ["masters/R-DS-MASTER.wav.enc"],
    "counts": {
      "works_created": 1, "works_reused": 0,
      "recordings_created": 1, "recordings_reused": 0,
      "releases_created": 2, "releases_reused": 0,
      "grants_created": 1, "grants_reused": 0,
      "credits_upserted": 3, "dsp_links_upserted": 3
    }
  }
}
```

### 2.4 Rifiuti `Fail-Closed` Verificati (`test_p2_b8_5_fail_closed_rejections`)

| Caso di Rifiuto | Richiesta / Azione | Esito Atteso & Osservato |
|---|---|---|
| Anonimo tenta download Full da endpoint pubblico | `GET /api/zav/public/updates/ZAV-PILOT-DS-PRIV/1` | **HTTP `403`** (`AUTH_REQUIRED_FOR_FULL`) |
| Anonimo tenta lettura privata contratto o master | `GET /api/zav/private/read?resource_type=agreement_document...` / `master_original...` | **HTTP `401`** (`AUTH_REQUIRED`) |
| Utente autenticato estraneo (`C-00002`) accede a deliverable `C-00001`/`C-00007` | Download Full, lettura contratto/master, `GET /api/zav/destinations` su `C-00007` | **HTTP `403`** (`TENANT_ACCESS_DENIED` / `TENANT_ISOLATION_BLOCK`) |
| Partner tenta `accepted` su pacchetto con ERN XSD non valido (`xsd=FAIL`, `cwr=PASS`) | `POST /api/zav/packages/partner-outcome` (`decision="accepted"`) | **HTTP `409`** (`CONFLICT_ERROR`) |
| Archivio pubblico corrotto o con `manifest.json` alterato aperto offline | `zav_player.py open <tampered> --offline` | **`is_signature_valid=false`** (rifiuto sia su ZIP corrotto sia su firma Ed25519 non valida) |

---

## 3. Matrice Player Gratuiti Cross-Platform (macOS · Windows · Linux)

Il packager riproducibile [`players/build_players.py`](../players/build_players.py) assembla la distribuzione completa a partire dal keyring pubblico esportato da `GET /api/zav/public/keys` e genera `SHA256SUMS.txt` + `release_manifest.json`.

| Piattaforma | Artefatto | Struttura Verificata | Chiavi Private | Verifica Eseguita |
|---|---|---|:---:|---|
| **macOS** | `ZAV-Player-macOS.zip` | `ZAV Player.app/Contents/Info.plist`, `MacOS/zav-player`, `Resources/zav_player.py`, `Resources/trusted_keys.json`, `Install-ZAV-Player-macOS.command` | **0** (verificato su ogni entry) | Build, integrità ZIP/SHA-256, assenza segreti, validazione manifest `.app`. **Smoke test nativo su host fisico macOS (Gatekeeper/launcher): dipendenza live pre-rilascio.** |
| **Windows** | `ZAV-Player-Windows.zip` | `zav_player.py`, `zav-player.bat`, `zav-player.ps1`, `install-windows.ps1`, `trusted_keys.json`, `player_config.json` | **0** (verificato su ogni entry) | Build, integrità ZIP/SHA-256, assenza segreti, registrazione estensioni `.zav/.zavlight/.zavdelta` nello script. **Smoke test nativo su host fisico Windows (PowerShell policy/HKCU): dipendenza live pre-rilascio.** |
| **Linux** | `ZAV-Player-Linux.tar.gz` | `zav-player-linux/zav_player.py`, `zav-player.sh`, `zav-player.desktop`, `install-linux.sh`, `trusted_keys.json` | **0** (verificato su ogni entry) | Build, integrità tar.gz/SHA-256, assenza segreti + **esecuzione live del bundle estratto (`zav-player.sh verify`)** su `ZAV-PILOT-DS-PUB_rev1.zavlight`. |

**Proprietà di scala e sicurezza del player (verificate nei Blocchi 6 e 8):**
- Rifiuto esplicito (`ValueError`) se un keyring contenente `private_raw_b64` o `PRIVATE KEY` viene passato a `build_all_distributions`.
- Verifica offline con sole chiavi pubbliche fidate, rilevamento revisioni online, copia gestita automatica su supporti in sola lettura (`0o555`/`0o444`), ripresa HTTP `206 Range` su `.part` con swap atomico post-verifica, e blocco immediato + purge cache chiavi su revoca o scadenza delega.
- Benchmark di scala su album realistico **10 tracce WAV 44,1 kHz (40,38 MiB)** (`tests/test_p1_player_scale.py`):
  - Emissione chunked: `~130 ms` · picco heap Python **`1,26 MiB`**
  - Verifica chunked: `~35 ms` · picco heap Python **`0,64 MiB`**
  - Download HTTP 206 Range interrotto a 10 MiB + resume: `~186 ms` · picco heap Python **`1,52 MiB`**
  - Decifratura chunked master: `~65 ms` · picco heap Python **`1,27 MiB`**

---

## 4. Anomalie Individuate, Corrette e Riprovate (Blocchi 1–8)

| # | Blocco / Commit | Anomalia Riscontrata | Correzione Applicata | Riprova |
|---:|---|---|---|---|
| 1 | Baseline (`b101e54`) | 7 test della suite iniziale fallivano su checkout pulito per credenziali locali hardcoded e percorso keystore risolto all'importazione | Risoluzione dinamica `OMA_CONFIG_DIR` / keystore, rimozione credenziali hardcoded e isolamento test HTTP | `tests/test_http_integration.py`, `tests/test_security_hardening.py` |
| 2 | Blocco 1 (`e57754d`) | Persistenza file segreti/keystore senza garanzia uniforme `0600` su creazione atomica | Imposto `os.chmod(..., 0o600)` in `backend/secret_store.py` e `ZavKeyService`, introdotto vault Scrypt+AES-GCM | `tests/test_p0_migration_recovery.py` |
| 3 | Blocco 2 (`58f7f40`) | Rotta audio legacy esponeva i byte originali senza distinguere preview territoriale; partner esterni bloccati senza membership generale | Separazione `GET /api/audio/<fid>/preview?territory=XX` (derivata non originale) vs originale `WORLDWIDE`, introdotto `access_scope='external_partner'` | `tests/test_p0_rightsholders_privacy.py` |
| 4 | Blocco 4 (`18e3654`) | Sub-delega esclusiva (`parent_grant_id`) entrava in auto-collisione `409` contro il proprio grant padre durante il controllo esclusività | Escluso esplicitamente `other["grant_id"] == parent_grant_id` nel controllo di sovrapposizione esclusiva (`backend/zav_api.py`), mantenendo validazione stretta di sottoinsieme su quote/territori/date | `tests/test_p0_mandates_disputes.py` |
| 5 | Blocco 5 (`3b5557b`) | Lunghezze record a larghezza fissa CISAC CWR v2.2 disallineate su `SPU`/`SWR`/`SPT`/`SWT` quando `soggetto_id` superava 9 caratteri | Troncamento deterministico `soggetto_id[:9]` in `backend/cwr_engine.py` e riallineamento larghezze `SPU=112`, `SPT=80`, `SWT=80` in `backend/zav/adapters.py` | `tests/test_cwr_v22.py`, `tests/test_p1_package_destinations.py` |
| 6 | Blocco 6 (`3ba6362`) | Percorsi di hashing, cifratura master e download caricavano l'intero archivio/WAV in memoria; `zav_player.py` necessitava gestione fail-closed su ZIP troncati/corrotti (`BadZipFile`) | Introdotto streaming a blocchi 256 KiB (`ZAVGCM1` + `stream_file_range` HTTP 206/416) e intercettazione `BadZipFile`/`KeyError`/`ValueError` in `verify_zav_archive_chunked` | `tests/test_p1_player_scale.py` |
| 7 | Blocco 7 (`f447438`) | Il receiver webhook `handle_sandbox_payment_webhook` richiedeva connessione SQLite in scrittura (`?mode=rw`) separata dai percorsi read-only | Aperto handle SQLite esplicito `?mode=rw` con `PRAGMA foreign_keys=ON` + `busy_timeout=5000` in `backend/zav_api.py`, oltre a riconciliazione crash `tokenByIssuanceId` anti-doppio-minting | `tests/test_p1_nft_billing.py` |
| 8 | Blocco 8 *(corrente)* | Nessuna anomalia bloccante nel backend durante il cablaggio end-to-end del pilota Dischi Sotterranei (`C-00007`); verificato il vincolo `CHECK(access_scope IN ('operator','rightsholder','external_partner'))` e la separazione `soggetto_id` per tenant nella fixture pilota | Cablata suite completa end-to-end `tests/test_p2_external_delivery.py` (5/5 test PASS) senza dover introdurre workaround o deroghe di sicurezza | `tests/test_p2_external_delivery.py` |

---

## 5. Checklist Dipendenze Operative Live (Prima del Rollout Esterno)

Le seguenti attività riguardano l'infrastruttura di produzione/staging e soggetti esterni, **non** sono state eseguite in questa sessione (per vincolo di non toccare Brody/Aruba senza approvazione) e rappresentano i prerequisiti operativi prima di una consegna reale a Dischi Sotterranei:

- [ ] **Cutover Schema v4 → v10 su Brody (`100.106.15.28:8420`):** backup integrale di `oma_stage_v3.db`, migrazione su copia verificata (`PRAGMA user_version = 10`, `foreign_key_check = 0`), export vault cifrato `.omavault` di chiave Ed25519 e KEK, e verifica ripristino a freddo.
- [ ] **Hardening systemd & sudoers su Brody:** installazione delle unità non privilegiate (`ops/systemd/oma.service`, `ops/systemd/oma-archive.service`) e della policy ristretta `ops/sudoers/oma-deploy` per il solo utente di deploy.
- [ ] **Deploy atomico su Aruba Staging (`https://www.pianodivino.com/OMA/`):** sincronizzazione frontend + `proxy.php` con verifica end-to-end di HTTP `206 Partial Content` / `Range` attraverso il reverse proxy Aruba su un pacchetto multi-megabyte.
- [ ] **Riconciliazione asset audio reali `C-00007` (Dischi Sotterranei):** nel database seed del repository (`data/oma.db`) `C-00007` è vuoto; su Brody occorre verificare quali master WAV/FLAC reali di `C-00007` sono effettivamente presenti nello spool/FTPS con SHA-256 valido prima di emettere pacchetti Full reali.
- [ ] **Testnet EVM pubblica (`ERC-5192`):** deploy del contratto [`contracts/ZavMandateSoulboundERC5192.sol`](../contracts/ZavMandateSoulboundERC5192.sol) su testnet pubblica approvata (es. Sepolia), acquisizione indirizzo contratto, chain ID e verifica con `experiments/zav/verify_attestation.py --rpc-url <testnet_rpc>`.
- [ ] **PSP Sandbox reale:** configurazione credenziali sandbox del prestatore di pagamento, segreto HMAC-SHA256 e URL webhook HTTPS raggiungibile `/api/zav/billing/webhook`.
- [ ] **Smoke test fisico macOS e Windows dei player gratuiti:** installazione e apertura reale di `ZAV-Player-macOS.zip` su un Mac pulito e `ZAV-Player-Windows.zip` su un PC Windows pulito (verifica Gatekeeper / PowerShell / associazioni file / aggiornamento online via Aruba).
- [ ] **Allineamento contrattuale e anagrafico con Dischi Sotterranei Srl:** conferma dei referenti operativi, DPID/IPI reali, copertine autorizzate e ricevuta firmata/accettata sul primo pacchetto pilota reale.

---

## 6. Gate Decisionale Finale per Giacomo Zavattoni (Go / No-Go)

| Decisione Richiesta | Opzione A (**GO · Avanza**) | Opzione B (**HOLD · Resta su Branch**) |
|---|---|---|
| **1. Merge & Cutover Brody (Schema v4 → v10 + systemd)** | Autorizzare merge di `incubator/zav-agent-kit` e finestra controllata di migrazione con backup `.omavault` su Brody | Mantenere il codice su `incubator/zav-agent-kit` fino a ulteriore revisione Astra |
| **2. Allineamento Aruba Staging & Test Range Live** | Autorizzare deploy atomico Aruba + prova Range multi-MB e distribuzione link download player | Rinviare aggiornamento pubblico su `pianodivino.com/OMA` |
| **3. Attivazione Testnet EVM Pubblica & PSP Sandbox** | Fornire endpoint RPC testnet + chiave deploy testnet e credenziali PSP sandbox | Mantenere `local_evm_rpc` e `local_simulation` come unico perimetro attivo |
| **4. Invio Pilota Reale a Dischi Sotterranei (`C-00007`)** | Autorizzare predisposizione del pacchetto pubblico + privato su 1 uscita reale con master verificato e raccolta ricevuta reale dal referente Dischi Sotterranei | Limitare la dimostrazione al pacchetto sintetico di questo dossier |

**Raccomandazione tecnica di OMA Master:** **GO condizionato al cutover controllato Brody + Aruba**, seguito nell'ordine da: (1) smoke test fisico macOS/Windows dei player gratuiti verso Aruba, (2) verifica asset master reali di 1 release `C-00007`, e (3) consegna pilota controllata a Dischi Sotterranei con raccolta della ricevuta reale.

---

## 7. Chiusura Rilievi Controverifica Indipendente Astra (Passaggi 1–4 · 9 dicembre 2026)

A seguito della controverifica indipendente di Astra su PR #4 (`#issuecomment-7530440022`), tutti e quattro i passaggi correttivi sono stati chiusi in ordine sul branch `incubator/zav-agent-kit` (senza modificare Brody/Aruba):

| Passaggio | Rilievo Astra Chiuso | Commit su `incubator/zav-agent-kit` | Suite Dedicata |
|---:|---|---|---|
| **1** | **P0 Identità con decisione indipendente (Schema v11) & soglia 13 tracce sul catalogo gestito:** separazione netta domanda gratuita (`submitted`, 0 diritti) → istruttoria indipendente (`under_review`, divieto auto-review) → decisione indipendente (`approved`/`rejected`, `decision_proof_sha256`) → abilitazione diritti separata (`rights_enabled`); documento + match esatto IPI + rappresentanza legale + 5 opere distinte + split 100% + revoca a cascata; limite 13 tracce sul catalogo gestito verificato su 12/13/14 anche con pacchetti parziali da 1 traccia e `POST /api/recordings` | `5a28dde` | `tests/test_audit_step1_identity_plan13.py` |
| **2** | **P0 Conservazione master nelle revisioni, pre-swap digest/identità, `unknown_package` non verificato & preview audio reale:** Full `.zav` e Delta `.zavdelta` conservati separatamente in `package_state/<hash>/deltas/` con `state.json` resistente a riavvio a freddo e comando `rollback` (il master cifrato resta intatto byte-per-byte); controllo pre-swap su `package_id`, `revision`, firma e SHA-256; `unknown_package` mai marcato `Verified`; preview audio trasposta realmente dal brano via FFmpeg (+ fallback Python PCM/Float), verificata spettralmente (picchi 440 Hz / 1000 Hz) | `82ce1d5` | `tests/test_audit_step2_master_preservation_preview.py` |
| **3** | **Scope dei privati, streaming `proxy.php` (`X-OMA-Subject`) & integrazione browser/desktop:** operatori ordinari bloccati su contratti/estratti/pacchetti altrui senza mandato esplicito o approvazione Owner (`admin_approvals` `modulo='private_read_exception'`), risoluzione deterministica `attachment_refs` per `(agreement_id, version)`, blocco bypass `X-OMA-Subject` su `accept`; `proxy.php` migrato a streaming puro (`CURLOPT_RETURNTRANSFER=false` + `WRITEFUNCTION`/`HEADERFUNCTION`) con inoltro `X-OMA-Subject`; selettore `#actingSubject` e modali gateway privato in `index.html`/`app.js`/`distribution.js`; sottocomando CLI `zav_player.py private-read` testato con account gratuito avente diritto e revoca immediata | `4e6e38a` | `tests/test_audit_step3_private_proxy_gui.py` |
| **4** | **Profilo esterno verificato imposto lato server, collisioni ID locali & drill di recupero v11:** `delivery_profile='external_verified'` imposto server-side per i partner esterni (non disattivabile dal client payload su DPID/IPI reali e artwork autorizzato); import round-trip in secondo catalogo con ID locali sovrapposti (`W-*`/`R-*`/`U-*`) gestito con rimappatura deterministica senza fusioni accidentali né duplicati su replay e `partner_acceptance='pending'` distinto da XSD/CWR `PASS`; drill recupero `.omavault` su host pulito v11 con recupero byte-per-byte sia di un originale contrattuale cifrato sia di un master WAV dal Full `.zav` | `2d93ebc` | `tests/test_audit_step4_verified_external_profile.py` |

---

## 8. Chiusura Seconda Controverifica Indipendente Astra (Blocchi 1–3 · 9 dicembre 2026)

A seguito della seconda controverifica di Astra su PR #4 (`#issuecomment-7552649123`), tutti e tre i blocchi correttivi sono stati chiusi in ordine su `incubator/zav-agent-kit` (senza modificare Brody/Aruba):

| Blocco | Rilievo Astra Chiuso | Commit su `incubator/zav-agent-kit` | Suite Dedicata |
|---:|---|---|---|
| **1** | **Perimetro dei privati (Schema v12):** mandato amministrativo vincolato a esatto oggetto (opera/registrazione), diritto, territorio (incluse esclusioni) e periodo attivo sia su `agreement_document` sia su `statement_extract` (righe filtrate strettamente al mandato); eccezioni Owner spostate nella tabella dedicata `zav_private_read_exceptions` vincolata a singolo `beneficiary_user_id`, singolo `resource_key` (wildcard `ALL` vietata), `valid_from`/`expires_at` e revoca immediata | `6a2ca01` | `tests/test_audit_r2_step1_private_scope.py` |
| **2** | **Metadati pubblici del Delta al riavvio offline/online e rollback:** `_merge_delta_manifest` / `_extract_public_manifest` applicati in `players/zav_player/zav_player.py` e `backend/zav/decoder_workstation.py` su aggiornamento online, riavvio a freddo offline, riavvio a freddo online, fallback `Service Unavailable` e `rollback` (verificati titolo, crediti, copertina autorizzata SHA-256 e link DSP) preservando intatto byte-per-byte il master cifrato nel Full `.zav` | `230e86d` | `tests/test_audit_r2_step2_delta_metadata_restart_rollback.py` |
| **3** | **Identità di destinazione vincolata senza override, confine di consegna `external_verified` & soglia commerciale "dalle 13 in su" (Schema v13):** in `external_verified` gli override DPID/IPI/legal_name non possono più sovrascrivere le identità configurate in `zav_partner_identities` (`422 IDENTITY_OVERRIDE_FORBIDDEN`); destinatari sconosciuti restano su `staging_internal` in emissione ma il confine di consegna esterno (`POST /api/zav/packages/import` cross-tenant) respinge `staging_internal` con `403 EXTERNAL_VERIFIED_PROFILE_REQUIRED`; soglia piano gratuito riallineata a **max 12 tracce gratis, a pagamento dalle 13 in su** (`FREE_PLAN_MAX_TRACKS = 12`, `FREE_PLAN_TRACK_LIMIT = 12`, `paid_from_tracks = 13`) | `de4c942` | `tests/test_audit_r2_step3_dest_identity_plan13.py` |

---

## 9. Chiusura Terza Controverifica Indipendente Astra (Blocchi 1–2 · 9 dicembre 2026)

A seguito della terza controverifica di Astra su PR #4 (`#issuecomment-7557348664`), entrambi i blocchi residui per la consegna di materiali reali (e l'igiene delle connessioni SQLite nei test) sono stati chiusi su `incubator/zav-agent-kit` senza interventi su Brody/Aruba:

| Blocco | Rilievo Astra Chiuso | Commit su `incubator/zav-agent-kit` | Suite Dedicata |
|---:|---|---|---|
| **1** | **Separazione tempo di autorizzazione (orologio UTC server) e periodo contabile + zero connessioni SQLite non chiuse:** rimosso `on_date` lato client dagli endpoint di autorizzazione (`/api/zav/private/read`, `/api/zav/delegations`); introdotto `get_server_utc_now()` come unica fonte temporale per validità mandato, rappresentanza, permessi master ed eccezioni operatore; filtro storico `periodo` applicato solo ai dati richiesti dopo l'autorizzazione attiva; un mandato scaduto non può più leggere un rendiconto storico nemmeno con `?on_date=...` spoofed; chiuse tutte le connessioni `sqlite3.connect` nei test con `contextlib.closing` (`UNCLOSED_DB_COUNT=0`) | `610607d` | `tests/test_audit_r3_step1_server_clock_auth.py` |
| **2** | **Vincolo controparte sull'import (`zav_tenant_identities` + `zav_import_delegations`, Schema v14):** introdotto legame server-side attestato dal Global Admin tra tenant ricevente e DPID ufficiale (con unicità attiva sul DPID) più delega esplicita temporizzata e revocabile (`grant_import_delegation`/`revoke_import_delegation`); `import_zav_package_roundtrip` verifica il DPID attestato nel pacchetto firmato PRIMA di qualsiasi validazione o scrittura su DB (`403 RECIPIENT_TENANT_MISMATCH`, zero scritture negli altri cataloghi); verificato scenario con mittente + due distinti partner validi (uno solo destinatario) + delegato temporaneo con scadenza UTC server e revoca | `4b09891` | `tests/test_audit_r3_step2_recipient_binding.py` |

---

## 10. Chiusura Controverifiche Indipendenti Astra R4–R7 & Nota Operativa Copertine Revocate (10–11 dicembre 2026)

I cicli di controverifica Astra R4, R5, R6 e R7 su PR #4 (chiusi positivamente da Astra in `#issuecomment-7614129637` su commit `da2ff6db63f40e40d03e0edbabd8c6ac0733810d`) hanno consolidato le garanzie di integrità del player cross-platform e del backend (verificate sia su macOS da Astra sia su VM isolata Windows Server 2025 `OMA-WIN-R7-20261210-DA2FF6D`, **160/160 test OK**, `UNCLOSED_DB_COUNT=0`):

| Round | Rilievi Chiusi | Commit | Suite & Evidenza |
|---|---|---|---|
| **R4** | `player_config.json` bundlato e copiato dagli installer per doppio clic / ShellExecute senza `--server` | `d771cfba` | `tests/test_audit_r4_windows_player_config.py` |
| **R5** | Aggiornamenti Full autenticati, copertine verificate offline nei container Full/Light/Delta, gestione controllata `service_unreachable` sul gateway `private-read` | `1a8a8895` | `tests/test_audit_r5_full_update_offline_covers_network.py` + `OMA-WIN-R5-20261210-1A8A889-FINAL` |
| **R6** | Protezione atomica `private-read --output`, rollback lossless `Full R1 → Delta R2 → Full R3 → R2 → R1` scrivibile/RO, recupero pulito da interruzioni/503/416, ciclo vita revoca copertine distinto dal ritiro pacchetto | `d25b4f8c` | `tests/test_audit_r6_file_safety_rollback_interrupt_cover_revoke.py` + `OMA-WIN-R6-20261210-D25B4F8` |
| **R7** | Vincolo firmato `required_base_full` (Delta ↔ Full base), rifiuto rigoroso HTML/missing-digest/empty/partial/JSON in `private-read --output`, isolamento stato per-copia (`copies/<copy_key>/`), stop consegne autenticate ordinarie su artwork revocato + accesso archivio `?archive_access=1` solo per operatore con audit + persistenza locale offline della revoca (`revocations.json`) + compatibilità Python ≤ 3.12 | `da2ff6db` | `tests/test_audit_r7_base_binding_gateway_isolation_cover_revoke.py` + `OMA-WIN-R7-20261210-DA2FF6D` |

### Nota Operativa Obbligatoria · Delta Sostitutivo su Base Full con Copertina Revocata

> **Regola operativa per gli operatori di catalogo OMA:**
> Quando una copertina incorporata in una revisione Full (es. `Full R3`) viene revocata (`revoke_artwork`), le nuove consegne pubbliche e autenticate ordinarie di `Full R3` vengono bloccate (`403 ARTWORK_REVOKED_DISTRIBUTION_HALTED`), mentre l'archivio storico firmato resta intatto.
> Se successivamente viene emesso un **Delta sostitutivo** (senza copertina oppure con una nuova copertina autorizzata) che dipende ancora da `Full R3` come `required_base_full`:
> 1. **Destinatari che possiedono già la base `Full R3`** possono continuare a utilizzarla localmente combinata al Delta sostitutivo (con soppressione della vecchia copertina revocata).
> 2. **Nuovi destinatari autorizzati privi della base `Full R3`** non possono scaricare ordinariamente `Full R3` a causa del blocco della vecchia copertina (`required_base_full_artwork_revoked=true`): per consegnare il master ai nuovi destinatari l'operatore **deve emettere un nuovo Full sostitutivo distribuibile** (privo della copertina revocata o con nuova copertina autorizzata).

---

## 11. Integrazione GUI, Proposta Visiva Mockup ZAV e Collaudo End-to-End (Passaggio Post-R7)

In esecuzione del passaggio successivo consigliato da Astra (`#issuecomment-7614129637`):

- **Proposta visiva da approvare (mockup interattivo degli stati motore):** [`docs/mockups/zav_gui_mockup_proposal.html`](mockups/zav_gui_mockup_proposal.html) — presenta i 6 stati chiave del flusso destinatario (Ospite con base Full `auth_required`, Autorizzato convergente + Gateway Privato, Diniego `403` + protezione HTML 200, Copertina revocata con nota Full sostitutivo, Pacchetto ritirato, Offline / Service Unreachable).
- **GUI Desktop del Free ZAV Player:** `players/zav_player/zav_player_gui.py` (comando `zav_player.py gui [file]`, bundlato in macOS, Windows e Linux tramite `players/build_players.py`, vincolato esclusivamente a `127.0.0.1` con token CSRF per sessione, credenziali OMA tenute solo in RAM, zero dipendenze GUI terze, nessuna chiave privata nel bundle).
- **Workstation Web OMA (`frontend/app.js` + `backend/zav_api.py`):** pannello `ZAV Packages → Workstation decoder` e modale `Unified Private Online Read Gateway` collegati direttamente allo stato completo del motore (`verify_public_copy` allineato a `_build_public_package_status`), con visualizzazione esplicita di compatibilità base master, revisione locale/disponibile, autenticazione, diniego (`401`/`403`), revoca pacchetto vs revoca copertina, accesso archivio operatore (`?archive_access=1`) e validazione Content-Type/SHA-256 sul gateway.
- **Collaudo end-to-end automatizzato su fixture sintetiche (incluso browser reale headless Chrome):** `tests/test_audit_r8_gui_integration_and_e2e.py`.
