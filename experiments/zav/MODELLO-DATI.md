# Dizionario Dati e Mappa di Migrazione ZAV (Fase 2)

Questo documento formalizza il modello dati integrato per il formato ZAV in OMA, conforme a `MAPPA-ZAV.md`, `SPEC.md` e al workflow di Fase 2.

## 1. Mappa di Migrazione Additiva (Schema v3 -> v4)

La migrazione è additiva e non altera i vincoli, le chiavi o i dati del catalogo legacy OMA preesistente:
- `backend/migrate_catalog.py`: aggiornato a supportare transizione a `PRAGMA user_version = 4`.
- `backend/zav_model.sql`: file DDL dedicato eseguito automaticamente nel passaggio alla versione 4.
- `backend/import_statement.py`: allineato alla versione 4.

## 2. Dizionario dei Campi e Nuove Entità Relazionali

### A. `package_snapshots`
Traccia ogni revisione immutabile pubblicata o revocata del pacchetto ZAV.
| Campo | Tipo | Vincoli | Descrizione |
|---|---|---|---|
| `package_id` | TEXT | NOT NULL | Identificativo permanente del pacchetto |
| `cliente_id` | TEXT | REFERENCES clients | Organizzazione / tenant titolare |
| `revision` | INTEGER | CHECK(revision >= 1) | Numero progressivo di revisione |
| `previous_revision` | INTEGER | CHECK(< revision) | Revisione di partenza per aggiornamenti incrementali |
| `profile` | TEXT | NOT NULL | Profilo applicativo (es. draft, partner, collecting) |
| `manifest_sha256` | TEXT | NOT NULL | Digest SHA-256 del manifesto |
| `package_sha256` | TEXT | NULL | Digest del container distribuito |
| `key_identifier` | TEXT | NULL | Identificativo KMS / chiave pubblica di verifica |
| `state` | TEXT | CHECK in ('draft', 'validated', 'released', 'revoked') | Stato del ciclo di vita dello snapshot |
| `created_at` | TEXT | NOT NULL | Timestamp ISO di creazione |
| `revoked_at` | TEXT | NULL | Timestamp eventuale revoca |
| `revocation_reason` | TEXT | NULL | Motivazione della revoca |

### B. `agreements`
Modella gli accordi contrattuali (7 tipologie di accordo) e le rispettive versioni immutabili.
| Campo | Tipo | Vincoli | Descrizione |
|---|---|---|---|
| `agreement_id` | TEXT | NOT NULL | Identificativo permanente dell'accordo |
| `cliente_id` | TEXT | REFERENCES clients | Organizzazione proprietaria dell'accordo |
| `version` | INTEGER | CHECK(version >= 1) | Versione immutabile dell'accordo |
| `agreement_type` | TEXT | NOT NULL | Tipo di accordo (publishing, master, sub-pub, sync, etc.) |
| `initiator_id` | TEXT | REFERENCES subjects | Parte proponente dell'accordo |
| `partner_id` | TEXT | REFERENCES subjects | Parte controparte / partner |
| `document_sha256` | TEXT | NOT NULL | Impronta crittografica del documento contrattuale |
| `status` | TEXT | CHECK in ('proposed', 'accepted', 'rejected', 'disputed', 'expired', 'revoked') | Stato giuridico dei termini |
| `created_at` | TEXT | NOT NULL | Timestamp ISO di redazione |
| `effective_from` | TEXT | NOT NULL | Data di inizio validità (YYYY-MM-DD) |
| `effective_to` | TEXT | CHECK(>= effective_from) | Data di cessazione o scadenza (NULL se a tempo indeterminato) |
| `terms_json` | TEXT | NULL | Clausole e parametri operativi in JSON |

### C. `right_grants`
Concessione puntuale di diritti (publishing admin, master license, neighbouring rights, etc.) per singola Opera o Registrazione.
| Campo | Tipo | Vincoli | Descrizione |
|---|---|---|---|
| `grant_id` | TEXT | PRIMARY KEY | Identificativo univoco della concessione |
| `cliente_id` | TEXT | REFERENCES clients | Organizzazione titolare |
| `agreement_id`, `agreement_version` | TEXT, INT | REFERENCES agreements | Vincolo all'accordo e alla versione esatta |
| `object_type` | TEXT | CHECK in ('work', 'recording') | Tipo di aggregato |
| `object_id` | TEXT | NOT NULL | ID dell'opera (`opera_id`) o del master (`registrazione_id`) |
| `right_type` | TEXT | CHECK in ('publishing_admin', 'master_license', 'synchronization', 'neighboring_rights', 'mechanical') | Diritto concesso |
| `grantor_id` | TEXT | REFERENCES subjects | Concedente |
| `grantee_id` | TEXT | REFERENCES subjects | Beneficiario / Mandatario |
| `exclusive` | INTEGER | CHECK in (0, 1) | Esclusiva territoriale |
| `territory_scope` | TEXT | NOT NULL | Ambito geografico (WORLDWIDE, TERRITORIAL, EXCLUDING) |
| `territories_included` | TEXT | NOT NULL | Territori ISO inclusi |
| `territories_excluded` | TEXT | NULL | Territori esclusi esplicitamente |
| `share_percent` | NUMERIC | CHECK(0..100.00) | Quota percentuale di titolarità/incasso |
| `right_status` | TEXT | CHECK in ('missing', 'declared', 'confirmed', 'disputed', 'expired') | Stato formale del diritto |
| `valid_from` | TEXT | NOT NULL | Inizio efficacia |
| `valid_to` | TEXT | NULL | Termine efficacia |
| `post_term_collection_months` | INTEGER | DEFAULT 0 | Mesi di coda incassi post-scadenza |

### D. `right_ledger_events`
Registro append-only immutabile a doppia data (tempo di registrazione !== tempo di efficacia).
| Campo | Tipo | Vincoli | Descrizione |
|---|---|---|---|
| `event_id` | TEXT | PRIMARY KEY | Identificativo univoco dell'evento |
| `cliente_id` | TEXT | REFERENCES clients | Organizzazione titolare |
| `object_type` | TEXT | CHECK in ('work', 'recording', 'agreement', 'grant') | Entità target |
| `object_id` | TEXT | NOT NULL | ID dell'oggetto interessato |
| `event_type` | TEXT | CHECK in ('proposed', 'accepted', 'rejected', 'disputed', 'amended', 'revoked', 'expired') | Tipo di evento registrato |
| `expected_version` | INTEGER | NOT NULL | Versione attesa per garantire consistenza ottimistica |
| `registered_at` | TEXT | NOT NULL | Timestamp di registrazione nel sistema (audit log) |
| `effective_at` | TEXT | NOT NULL | Timestamp di decorrenza ed efficacia giuridica |
| `actor_id` | TEXT | NOT NULL | Identificativo dell'attore autenticato |
| `correlation_id` | TEXT | NULL | ID di correlazione per transazioni e messaggi esterni |
| `proof_sha256` | TEXT | NULL | Hash di prova (firma, ricevuta o snapshot) |
| `payload_json` | TEXT | NOT NULL | Dati dell'evento |

## 3. Garanzie di Integrità e Conservazione Entità Musicali
1. **Multi-traccia per ISRC / Release Multiple:** Una registrazione (`recordings`) mantiene la propria chiave univoca per catalogo e ISRC normalizzato. Può comparire su release differenti con posizioni, dischi o tracklist distinte senza mai duplicare il master.
2. **Medley Multi-Opera:** Un master (`registrazione_id`) conserva relazioni verso una o più opere distinte con ordinamento esplicito (`recording_works`), preservando la singolarità del file master.
3. **Omonimie e Opere senza ISWC:** Le opere possiedono un identificativo immutabile generato (`opera_id`). Due opere con identico titolo o in attesa di codice ISWC non entrano in collisione e mantengono identità e codici distinti.
4. **Procedura di Backup & Restore Certificata:** Procedura testata in `tests/test_backtest_bt02.py` con verifica esatta della coincidenza dei conteggi e delle quote economiche pre-migrazione.
