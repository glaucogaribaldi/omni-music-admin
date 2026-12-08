# Checkpoint Fase 06 — Gestire contestazioni e sala trattative

- **Stato:** COMPLETATA
- **Commit di partenza:** `c21553b` (branch `incubator/zav-agent-kit`)
- **File creati / modificati:**
  * `experiments/zav/disputes.py`: motore neutrale delle sale trattative (`ZavDisputeManager`), gestione della clausola di reperibilita per utenti Premium, sospensione selettiva circoscritta al solo perimetro controverso (senza congelare il catalogo), chat auditabile senza effetti traslativi, proposte di rettifica versionate, invalidazione automatica delle precedenti approvazioni a ogni controproposta, divieto di decisione unilaterale da parte della piattaforma/agenti e interfaccia contabile (istruzioni di rettifica per accordi retroattivi destinate a Fase 7).
  * `tests/test_backtest_bt06.py`: suite backtest BT06 (7 test formali completi: sospensione mirata dei soli 10 punti in Belgio con catalogo al 90% operativo, blocco tentativi estranei o senza consenso di reperibilita, separazione del consenso tra chat e approvazione split con controparte gratuita, controproposta che supera e invalida la versione precedente, blocco composizione in caso di cointeressato mancante, doppio clic idempotente e rifiuto motivato, accordo futuro vs accordo retroattivo con emissione dell'istruzione di rettifica contabile `LEDGER_ADJUSTMENT_POSTING`).
  * `experiments/zav/checkpoints/FASE-06.md`: questo verbale di completamento.

### Esecuzione Backtest BT06 & Risultati Osservati
Comando eseguito: `python3 -B -m unittest tests/test_backtest_bt06.py -v`
- **test_bt06_1_targeted_suspension_without_freezing_catalog:** OK (due rivendicazioni sui medesimi 10 punti in Belgio: sospensione circoscritta ai soli 10 punti, restanti 90 punti del catalogo perfettamente operativi e non bloccati).
- **test_bt06_2_reachability_consent_and_stranger_attempts:** OK (apertura permessa solo a titolari Premium che abbiano esplicitamente sottoscritto la clausola di reperibilita; estranei respinti con PermissionError).
- **test_bt06_3_chat_does_not_transfer_rights_and_free_counterparty:** OK (la controparte verificata partecipa gratuitamente; i messaggi di discussione in chat hanno valore esclusivamente informativo e non alterano diritti ne quote).
- **test_bt06_4_counterproposal_invalidates_prior_approvals:** OK (la formulazione di una controproposta v2 invalida all'istante la proposta v1, rendendola `superseded` e non piu approvabile).
- **test_bt06_5_missing_co_claimant_blocks_settlement:** OK (in presenza di 3 aventi diritto, l'accordo di 2 non conclude il caso; il silenzio del terzo mantiene la stanza in trattativa senza alcuna decisione forzata o unilaterale).
- **test_bt06_6_double_click_idempotency_and_rejection:** OK (doppio clic su approvazione gestito in modo idempotente; rifiuto formale motivato registrato e storicizzato).
- **test_bt06_7_future_agreement_vs_retroactive_adjustment_instruction:** OK (un accordo con efficacia futura lascia intatto il passato; un accordo con efficacia retroattiva genera l'istruzione formale `LEDGER_ADJUSTMENT_POSTING` pronta per essere contabilizzata nel ledger di Fase 7).

### Risultati Suite Completa OMA & ZAV
1. **Suite OMA estesa:** `python3 -B -m unittest discover -s tests -v` -> **69/69 test superati** in 24.6s (zero regressioni).
2. **Suite ZAV Lab:** `python3 -B demo.py` e `python3 -B -m unittest -v` in `experiments/zav/` -> **11/11 test superati**.

### Decisioni e Note Operative
- Rispetto assoluto della neutralita della piattaforma sancita in `CONTESTAZIONI.md`: OMA custodisce le prove e applica solo esiti approvati all'unanimita dalle parti coinvolte nel perimetro, con zero decisioni arbitrarie o unilaterali da parte del sistema o di oma-master.
- Nessun blocco tecnico riscontrato.

### File da leggere per la Fase 7
1. `experiments/zav/checkpoints/FASE-06.md`
2. `experiments/zav/WORKFLOW-ZAV.md` (sezione Fase 7 — Regolare rendiconti, quote e rettifiche)
3. `experiments/zav/IDENTITA-E-RENDICONTI.md`
