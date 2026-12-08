# Checkpoint Fase 04 — Emettere e aggiornare pacchetti autentici

- **Stato:** COMPLETATA
- **Commit di partenza:** `fb54ed7` (branch `incubator/zav-agent-kit`)
- **File creati / modificati:**
  * `experiments/zav/packager.py`: emittente ufficiale ZAV (`ZavPackager`), servizio crittografico (`ZavKeyService`) con Ed25519 e AES-256-GCM, validazione audio WAV PCM 16/24/32-bit, WAV Float 32-bit e FLAC 44.1 kHz, e gestione pacchetti Completi, Leggeri e Delta.
  * `tests/test_backtest_bt04.py`: suite backtest BT04 (5 test formali di fedelta audio, rilevamento manomissioni manifesto, revoca chiavi di firma, lock concorrenza/idempotenza e misura byte pacchetti con zero master bytes nel delta).
  * `experiments/zav/examples/official_test_v1.zav`: file ufficiale di ambiente test profilo Completo (133.922 byte) con master WAV 24-bit.
  * `experiments/zav/examples/official_test_v2.zavlight`: file ufficiale di ambiente test profilo Leggero (1.711 byte) con riferimenti SHA-256.
  * `experiments/zav/PACCHETTO-E-REVISIONI.md`: specifica versionata del formato contenitore, profili, crittografia e audio.
  * `experiments/zav/checkpoints/FASE-04.md`: questo verbale di completamento.

### Esecuzione Backtest BT04 & Risultati Osservati
Comando eseguito: `python3 -B -m unittest tests/test_backtest_bt04.py -v`
- **test_bt04_1_audio_assets_round_trip_and_formats:** OK (round-trip byte-perfect: WAV PCM 16/24/32-bit, WAV Float 32-bit e FLAC conservano identico SHA-256 ed esatta integrita).
- **test_bt04_2_tampered_manifest_fails_verification:** OK (la manomissione del manifesto o dei metadati fa fallire la verifica della firma Ed25519).
- **test_bt04_3_key_revocation_invalidates_signatures:** OK (la revoca di una chiave invalida all'istante la verifica delle revisioni corrispondenti: diagnostica REVOKED).
- **test_bt04_4_concurrency_and_retry_idempotency:** OK (lock optimistico su `package_snapshots`: emissione concorrente sulla stessa revisione bloccata con errore di conflitto; esattamente una sola riga a DB).
- **test_bt04_5_measure_full_light_and_mandate_delta_zero_master_bytes:** OK (misure certificate: Full 116.789 byte, Light 1.881 byte, Mandate Delta 1.219 byte; confermati **zero byte di file master nel delta** con divieto strutturale).

### Misure dei Tre Pacchetti di Prova
- **Pacchetto Completo (.zav):** 116.789 byte (include master audio originali).
- **Pacchetto Leggero (.zavlight):** 1.881 byte (solo riferimenti SHA-256).
- **Pacchetto Delta Mandati (.zavdelta):** 1.219 byte (**0 byte** di file audio).

### Risultati Suite Completa OMA & ZAV
1. **Suite OMA estesa:** `python3 -B -m unittest discover -s tests -v` -> **53/53 test superati** in 19.1s (nessuna regressione pregressa).
2. **Suite ZAV Lab:** `python3 -B demo.py` e `python3 -B -m unittest -v` in `experiments/zav/` -> **11/11 test superati**.

### Decisioni e Note Operative
- La firma Ed25519 e la cifratura AES-256-GCM operano senza dipendenze esterne pesanti (usando `cryptography` nativo già validato).
- Nessun blocco tecnico riscontrato.

### File da leggere per la Fase 5
1. `experiments/zav/checkpoints/FASE-04.md`
2. `experiments/zav/WORKFLOW-ZAV.md` (sezione Fase 5 — Sette accordi e proiezioni per destinatario)
3. `experiments/zav/agreement-forms.en.json` e `experiments/zav/IDENTITA-E-RENDICONTI.md`
