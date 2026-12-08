# Missione OpenClaw · integrare ZAV in OMA

Parti dalla radice del repository sul branch di incubazione. Leggi la [mappa tecnica](MAPPA-ZAV.md) e usa il [workflow definitivo in otto fasi](WORKFLOW-ZAV.md) come fonte per ordine, dipendenze, backtest e chiusura. Le [schede S0–S6](TASKS.md) sono materiale tecnico di supporto.

> Realizza l’integrazione ZAV in OMA seguendo le otto fasi. Inizia dalla baseline del checkout e registra gli SHA. Per ogni fase produci componenti, prove riproducibili, risultati attesi e osservati. Correggi gli scostamenti prima di passare alle dipendenze successive. Sviluppa su branch e staging con dati sintetici e traccia gli eventuali blocchi reali. In fase 8 simula l’intera esperienza da utente, correggi gli errori, ripeti il ciclo da zero e consegna il report di tutte le funzioni con suggerimenti. Come ultima operazione costruisci e collauda l’agente OpenClaw dedicato OMA Master e completa la consegna amministrativa secondo il protocollo, conservando il recupero del proprietario umano.

Il primo comando di smoke test del laboratorio è `python3 -B demo.py` dalla cartella `experiments/zav/`. La fase 1 include anche la suite OMA. Il [copione finale](COLLAUDO-E-CONSEGNA.md) va letto all’inizio per preparare utenti, evidenze e ambienti necessari. Nessun verbale di esecuzione è implicito nella pubblicazione del piano.
