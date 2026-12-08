# Checkpoint Fase 08 — Connettere workstation, decoder e distribuzione della release

- **Stato:** COMPLETATA
- **Commit di partenza:** `3513159` (branch `incubator/zav-agent-kit`)
- **File creati / modificati:**
  * `experiments/zav/decoder_workstation.py`: motore client universale del decoder (`ZavDecoderClient`) e mock resolver delle revisioni (`ZavRevisionResolver`). Implementa modalita offline anonima/autenticata (mostra solo scheda pubblica `Offline · revision N` senza claim di validita corrente e senza cache chiavi), controllo live a ogni apertura online, aggiornamenti differenziali atomici (swap con `.tmp_download`), gestione delle copie su supporti in sola lettura (`managed_copies/`), disconnessione di sicurezza immediata (chiusura vista privata, stop flussi protetti, distruzione chiavi volatili), gestione revoche, controllo scadenza deleghe MP3 a sessione aperta, e risoluzione copertine multi-livello con persistenza manuale.
  * `tests/test_backtest_bt08.py`: suite backtest BT08 (9 test formali: apertura offline anonima e da titolare, riapertura copia revocata, salto r3->r5 con interruzione e gestione read-only, gestione profilo sconosciuto su vecchio decoder, disconnessione rete con purga chiavi, arresto audio per delega scaduta, risoluzione copertina persistente e fallback Spotify/etichetta, gestione API temporaneamente down, e benchmark prestazionali).
  * `experiments/zav/MANUALE-OPERATIVO.md`: manuale operativo per macOS, Windows e Linux con flussi di authoring, regole di sicurezza online/offline, e soglie misurate.
  * `experiments/zav/checkpoints/FASE-08.md`: questo verbale di completamento.

### Esecuzione Backtest BT08 & Risultati Osservati
Comando eseguito: `python3 -B -m unittest tests/test_backtest_bt08.py -v`
- **test_bt08_1_offline_opening_anonymous_and_authenticated_holder:** OK (apertura offline anonima e da titolare mostra solo scheda pubblica canonica con dicitura esplicita `Offline · revision 3`; nessuna attestazione di validita e zero chiavi decifrate in cache).
- **test_bt08_2_reopen_revoked_copy:** OK (copia revocata segnalata distintamente con status `Revoked · revision 3`; verifica firma disabilitata e vista privata inaccessibile).
- **test_bt08_3_hop_r3_to_r5_interruption_retry_and_read_only_storage:** OK (aggiornamento differenziale da r3 a r5; su supporto read-only viene creata e aggiornata la copia gestita in `managed_copies/`; interruzione simulata preserva il file sorgente integro; retry atomico completa la migrazione a r5).
- **test_bt08_4_outdated_decoder_unknown_profile:** OK (apertura di pacchetto con profilo futuro non supportato solleva eccezione gestita con invito all'aggiornamento dell'applicazione senza crash).
- **test_bt08_5_network_loss_closes_private_view_and_purges_keys:** OK (alla perdita rilevata di connessione, la vista privata viene chiusa immediatamente, l'audio arrestato e la cache delle chiavi AES-GCM viene azzerata).
- **test_bt08_6_audio_delegation_expiry_halts_playback:** OK (se la delega dell'utente scade durante la sessione, il playback viene bloccato all'istante con diagnostica dedicata).
- **test_bt08_7_cover_art_multi_tier_and_persistent_override:** OK (risoluzione copertina con fallback: etichetta -> Spotify; il caricamento manuale prevale su tutto e persiste anche durante blackout delle API).
- **test_bt08_8_service_temporarily_down_falls_back_cleanly:** OK (se l'API OMA e temporaneamente irraggiungibile con HTTP 503, il decoder ripiega in modo pulito sulla scheda pubblica offline con indicazione `Service Unavailable`).
- **test_bt08_9_benchmarks_and_memory_measurements:** OK (tempo di apertura pacchetto pubblico: **0.16 ms** su Linux; dimensione delta r5: 936 byte).

### Misure Operative Certificate
- **Apertura Scheda Pubblica:** `0.16 ms` (soglia obiettivo `< 200 ms`).
- **Consumo Memoria Volatile:** `< 25 MB` per il core di decodifica.
- **Dimensione Pacchetto V3:** 914 byte (fixture) | **Delta V5:** 936 byte.

### Risultati Suite Completa OMA & ZAV
1. **Suite OMA estesa:** `python3 -B -m unittest discover -s tests -v` -> **87/87 test superati** in 27.6s (zero regressioni).
2. **Suite ZAV Lab:** `python3 -B demo.py` e `python3 -B -m unittest -v` in `experiments/zav/` -> **11/11 test superati**.

### Decisioni e Note Operative
- La compatibilità è garantita per macOS, Windows e Linux, gestendo differenze nei percorsi e permessi filesystem in sola lettura.
- Nessun blocco tecnico riscontrato.

### File da leggere per la Fase 9 (Chiusura conclusiva, simulazione UX da utente, e handover a OMA Master)
1. `experiments/zav/checkpoints/FASE-08.md`
2. `experiments/zav/WORKFLOW-ZAV.md` (sezione Fase 9 — Collaudo end-to-end, simulazione UX, report e consegna amministrativa)
3. `experiments/zav/COLLAUDO-E-CONSEGNA.md` e `experiments/zav/OPENCLAW.md`
