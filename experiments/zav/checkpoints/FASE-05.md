# Checkpoint Fase 05 — Verificare titolari, accordi e passaggi di catalogo

- **Stato:** COMPLETATA
- **Commit di partenza:** `b3a0547` (branch `incubator/zav-agent-kit`)
- **File creati / modificati:**
  * `experiments/zav/agreements.py`: motore di gestione identita (`ZavIdentityRegistry`), 7 moduli contrattuali standard inglesi (ROY, DST, LIC, OWN, PUB, SUB, NR), 2 flussi di lavoro (`new_agreement` versionato e `register_signed_agreement` con trascrizione documento originale), servizio fatturazione iniziatore (`ZavBillingService`) con deduplica callback, motore proiezioni territoriali (FR/BE/IT/LU) e gate di accesso ai master audio.
  * `tests/test_backtest_bt05.py`: suite backtest BT05 (9 test formali: verifica persona/societa con 5 titoli e split, esecuzione 7 form e 2 workflow, calcolo quote 40% x 25% = 10%, invalidazione firme a modifica termini, idempotenza accettazione, singola fattura iniziatore e callback doppio, conflitto pretendenti esclusivi, proiezione mappa territoriale a data di efficacia, gate formato MP3/WAV e soglia piano 13 tracce).
  * `experiments/zav/checkpoints/FASE-05.md`: questo verbale di completamento.

### Esecuzione Backtest BT05 & Risultati Osservati
Comando eseguito: `python3 -B -m unittest tests/test_backtest_bt05.py -v`
- **test_bt05_1_identity_verification_individuals_and_companies:** OK (autore verificato con IPI; batterista/performer verificato senza IPI tramite IPN/prova; omonimo con ID distinto; societa con split copiati/mancanti respinta con ValueError; societa con 5 titoli e split indipendenti validata).
- **test_bt05_2_execution_of_all_seven_forms_and_two_workflows:** OK (eseguiti ROY, DST, LIC, OWN, PUB, SUB su workflow new_agreement e NR su workflow register_signed_agreement con hash SHA-256 del PDF originale).
- **test_bt05_3_mathematical_sub_quota_calculation:** OK (calcolo matematico quota sub-editore 40% x 25% = 10.00% netto esatto al decimale).
- **test_bt05_4_terms_update_invalidates_prior_signature:** OK (la modifica dei termini genera la v2 e invalida immediatamente la firma apposta dal partner sui termini precedenti).
- **test_bt05_5_repeated_acceptance_idempotency:** OK (l'accettazione ripetuta dello stesso accordo opera in modo idempotente senza errori ne duplicazioni).
- **test_bt05_6_initiator_billing_and_duplicate_callback_handling:** OK (addebito e fatturazione imputati all'iniziatore, destinatario gratuito; deduplica callback provider con garanzia di una sola fattura emessa).
- **test_bt05_7_competing_exclusive_claimants_conflict_detected:** OK (rilevato e bloccato conflitto tra due pretendenti simultanei in esclusiva sullo stesso diritto e territorio).
- **test_bt05_8_territorial_map_projection_fr_be_it_lu:** OK (proiezione territoriale prima e dopo la data di decorrenza: nel 2026 attiva solo Italia, nel 2027 attive Francia e Belgio, Lussemburgo scoperto; l'accettazione formale non anticipa l'efficacia temporale).
- **test_bt05_9_master_access_gate_and_plan_limits:** OK (utente non Premium respinto; utente Premium con permesso MP3 puo ascoltare ma download WAV bloccato se privo di ruolo; destinatario gratuito accetta accordi liberamente, ma esportazione/importazione nel gestionale bloccata oltre 13 tracce).

### Risultati Suite Completa OMA & ZAV
1. **Suite OMA estesa:** `python3 -B -m unittest discover -s tests -v` -> **62/62 test superati** in 22.3s (zero regressioni).
2. **Suite ZAV Lab:** `python3 -B demo.py` e `python3 -B -m unittest -v` in `experiments/zav/` -> **11/11 test superati**.

### Decisioni e Note Operative
- Conformita rigorosa al modello billing di `agreement-forms.en.json`: l'onere economico grava solo sull'iniziatore della transazione contrattuale, mentre il destinatario ha sempre accesso gratuito per accettare.
- Nessun blocco tecnico riscontrato.

### File da leggere per la Fase 6
1. `experiments/zav/checkpoints/FASE-05.md`
2. `experiments/zav/WORKFLOW-ZAV.md` (sezione Fase 6 — Contestazioni e sala trattative)
3. `experiments/zav/CONTESTAZIONI.md`
