# Checkpoint Fase 03 — Validare i messaggi musicali per partner

- **Stato:** COMPLETATA
- **Commit di partenza:** `da40f40` (branch `incubator/zav-agent-kit`)
- **File creati / modificati:**
  * `experiments/zav/adapters.py`: adapter ZAV per snapshot autorizzato destinatario, validatore ERN 4.3.2 (lxml XMLSchema), validatore CWR v2.2 (standard CISAC), emissione ricevute crittografiche (`ValidationReceipt`) e doppio controllo (`double_check_gate`).
  * `experiments/zav/examples/valid_ern_432.xml`: fixture sintetica di riferimento conforme a ERN 4.3.2 XMLSchema.
  * `tests/test_backtest_bt03.py`: suite di backtest BT03 con 8 test su casi validi, invalidi, disconnessioni validatore, digest alterati, ACK isolati e perimetro tenant.
  * `experiments/zav/checkpoints/FASE-03.md`: questo verbale di completamento.

### Esecuzione Backtest BT03 & Risultati Osservati
Comando eseguito: `python3 -B -m unittest tests/test_backtest_bt03.py -v`
- **test_bt03_1_all_valid_messages_pass_gate:** OK (tutti i messaggi ERN e CWR conformi, digest coincidenti: il gate abilita lo snapshot alla firma).
- **test_bt03_2_ern_invalid_fails_gate:** OK (bloccata firma se anche un solo ERN contiene errori di sintassi o schema).
- **test_bt03_3_cwr_invalid_fails_gate:** OK (bloccata firma se il file CWR viola le lunghezze fisse CISAC o la gerarchia record).
- **test_bt03_4_validator_unavailable_fails_gate:** OK (validatore esterno offline/in timeout fa fallire il gate, impedendo l'emissione di bozze non certificate).
- **test_bt03_5_missing_receipt_for_second_release_fails_gate:** OK (mancanza della ricevuta anche solo per una release del lotto blocca la firma con motivazione esplicita).
- **test_bt03_6_digest_changed_after_validation_fails_gate:** OK (qualsiasi alterazione del payload successiva al controllo invalida il gate con errore di tampering).
- **test_bt03_7_ack_mismatched_batch_isolated:** OK (ricezione di ACK per batch differente isolata in quarantena senza mutazioni a database).
- **test_bt03_8_recipient_isolation_and_nr_default:** OK (isolamento multi-tenant garantito: vietato esportare opere/release altrui; assenza di record Neighboring Rights non conferisce titolarita implicita).

### Risultati Suite Completa OMA & ZAV
1. **Suite OMA estesa:** `python3 -B -m unittest discover -s tests -v` -> **48/48 test superati** in 17.7s (zero errori o regressioni).
2. **Suite ZAV Lab:** `python3 -B demo.py` e `python3 -B -m unittest -v` in `experiments/zav/` -> **11/11 test superati**.

### Matrice Validatori & Profili
| Standard | Profilo | Validatore Utilizzato | Versione | Modalita | Risultato Tecnico |
|---|---|---|---|---|---|
| DDEX ERN | ERN_4.3.2 | `lxml.etree.XMLSchema` su `release-notification.xsd` | lxml 6.2.1 | Locale offline / riproducibile | Valido (ReleaseAdmin/PartyList/ResourceList) |
| CISAC CWR | CWR_2.2 | `oma_cwr_validator` (CWR Toolkit rules) | 2.2.0-cisac | Algoritmico su tracciati fissi | Valido (HDR:89, GRH:80, NWR:115, SWR:112, GRT:80, TRL:80) |

### Decisioni e Note Operative
- Il doppio controllo e rigorosamente fail-closed: nessuna firma o emissione puo avvenire senza ricevuta valida e coincidenza del digest binario.
- Nessun blocco tecnico riscontrato.

### File da leggere per la Fase 4
1. `experiments/zav/checkpoints/FASE-03.md`
2. `experiments/zav/WORKFLOW-ZAV.md` (sezione Fase 4 — Emissione, revisioni e confine pubblico)
3. `experiments/zav/TASKS.md` (scheda S2)
