---
name: oma-verifica
description: Verifica una milestone di Omni Music Admin su staging tramite record, prove ripetibili ed evidenze operative. Usare prima di dichiarare completato un modulo OMA.
---

# Revisione OMA

Lavora nella copia di staging della revisione assegnata. Annota commit, ambiente, versione SQLite e dati di prova. Tieni distinti un riscontro sul sito, un test locale e un log Brody. Conserva gli identificativi delle prove, oscurando segreti e dati personali.

1. Esegui `python3 -m unittest discover -s tests -v` dalla radice. Per la migrazione usa `python3 backend/migrate_catalog.py data/oma.db <nuovo-file.sqlite>`. Registra conteggi, esito di foreign_key_check e quadratura per valuta. Confronta gli ID e i record di origine.
2. Catalogatore: verifica opera senza ISWC, cover e medley. Verifica CWR sulla lunghezza dei record e sul profilo del destinatario. Usa un ACK di test con esito diverso per due opere.
3. Distribuzione: collega il test a un file reale di staging. Registra hash locale e remoto, tentativo fallito, ripresa e verifica prima della pulizia. ERN richiede un payload e un riscontro di prova.
4. Royalties: importa due volte lo stesso file, poi prova una riga ignota, uno storno e un'eccezione. Riconcilia fonte, riga, beneficiario, valuta e base. Un periodo chiuso conserva le attribuzioni originali.
5. Contratti e live: richiedi una busta di test con due firmatari e ricevuta finale. Verifica che il cambio data riapra la pratica. Per ogni rapporto NR verifica il mandato e il riscontro associato.
6. Operazioni: verifica autenticazione e autorizzazioni lato server con due identità di staging. Per i fogli prova entrambe le direzioni, una modifica concorrente e la replica integrale nel MASTER. Per lo stato H24 allega ultimo heartbeat, esito e data.
7. Classifica ogni risultato come verificato, simulato, mancante o non osservabile. Correda ogni risultato con file, comando o evidenza. Invia a Giacomo il riepilogo delle differenze e il link alla PR.

I controlli e i calcoli girano senza LLM. Usa il modello per revisione e interpretazione. Non inviare materiali a partner o enti. L'approvazione di Giacomo si applica al destinatario e alla versione esatta. Chiusure e deploy su dati reali rimangono separati dalle prove.
