# Piano di costruzione

## S0 · Giro locale disponibile

Eseguire la demo e i test descritti nel README. Due opere, due registrazioni, due release, un mandato editoriale e una licenza master. La fixture di eventi è ordinata, in memoria e affidabile per costruzione. L'identificativo attore della fixture non è un'identità autenticata. Il profilo draft contiene un manifesto pubblico con campi ammessi espliciti. Gli ID di opere e registrazioni sono distinti nel dataset. L'estensione ufficiale è riservata.

## S1 · Prima scheda da prendere | Adattatori OMA e doppio controllo

**Ingresso.** Snapshot sintetico autorizzato, destinatario, insieme di opere e release, revisione. Creare un adapter nell'incubatore. Partire da `backend/ern.py`, dai test `tests/test_distribution.py` e da `build_cwr_v22_payload` in `backend/cwr_engine.py`, usato da `tests/test_cwr_v22.py`. Verificare firme, formati e dipendenze sul checkout. `backend/cwr_sync.py` riguarda il registro Sheets. Individuare gli effettivi controlli esterni e il modo per ripeterli.

**Compito.** Generare i messaggi completi per le due release e per le opere del partner. Validarli separatamente. Produrre ricevute per ogni messaggio con standard, profilo, versione del validatore, digest e diagnostica. Il risultato aggregato è pronto per firma solo se esiste un esito positivo per ogni messaggio previsto e ciascun digest coincide. Dopo qualsiasi variazione ai termini o al catalogo verificare la revisione risultante. Conservare ricevute e messaggi privati fuori dalla vista pubblica.

**Prove.** Eseguire i validatori reali su un caso valido, un ERN errato con CWR valido e un CWR errato con ERN valido. Coprire anche un validatore indisponibile, una release senza ricevuta e un messaggio modificato dopo il controllo. Dimostrare che una bozza non può essere emessa. Se manca uno strumento esterno, documentare cosa manca e terminare gli adapter e i test eseguibili. Distinguere chiaramente simulazioni ed esiti indipendenti.

**Uscita.** Consegnare un comando ripetibile, risultati per ciascuna prova e file modificati. S1 si chiude con la dimostrazione dei due controlli reali. Passare alla firma in S2.

## Lavoro successivo

| Tappa | Dipende da | Consegna e prova che la chiude |
|---|---|---|
| S2 · Emissione OMA e archivio completo | S1 | Specifica e schema versionati, gestione chiavi lato emittente, manifesto firmato, master cifrati, aggiornamento leggero. Aprire offline con radice fidata, rilevare alterazione e confrontare byte e pesi. |
| S3 · Identità e accesso agli asset | S2 | Account e organizzazioni, verifica diritto, soglia Premium, download per formato, contratti pertinenti. Quattro identità devono ottenere viste diverse su due registrazioni nello stesso file. Provare revoca e scadenza. |
| S4 · Registro condiviso e reimport | S2, S3 | Persistenza con eventi versionati, attore autenticato, contratto e data effettiva. Accettare, rifiutare, prorogare, revocare. Rieseguire un import e importare una versione superata. Verificare simultaneità, conflitti, separazione editoriale/master e perimetro territoriale. |
| S5 · Decoder gratuito e arricchimento | S2, S3 | Drag-and-drop, lettura offline, stato online, account, player e link, flusso cover API/manuale. Provare singolo e album con artwork differenti, API indisponibile e ascolto autorizzato. Registrare esito per macOS, Windows e Linux. |
| S6 · Dimostrazione di scambio | S4, S5 | Un operatore esterno ripete il viaggio IT → partner estero con file completo/leggero, DDEX/CWR estraibili per gli autorizzati, vecchia revisione e date di confine. Riportare limiti di copertura AIE/produttori e tracciati accettati dai destinatari. |

Le prove aggiuntive per S3, S4 e S6 coprono la verifica di persone e società, l'accesso ai contratti, gli estratti per beneficiario, i tre flussi contabili e le competenze storiche. Vedi [casi di accettazione](IDENTITA-E-RENDICONTI.md).

Per S2, S4 e S5 valgono anche le [prove di aggiornamento automatico e copertura territoriale](DECODER-E-TERRITORI.md). Verificare le copie correnti a ogni apertura, l'uscita dalla vista privata alla perdita della rete e la conservazione di tutti gli accordi nelle revisioni complete e leggere.
