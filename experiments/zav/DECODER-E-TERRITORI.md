# Decoder gratuito, revisioni e accordi territoriali

Queste regole si applicano alle emissioni ufficiali e ai pacchetti completi e leggeri. Sono requisiti da implementare in S2, S4 e S5.

## Apertura e aggiornamento

| Evento | Comportamento del decoder |
|---|---|
| Apertura online, anche anonima | Verificare firma e integrità del file locale e contattare immediatamente il servizio OMA configurato dal decoder. Inviare identificativo e revisione, senza caricare il file o il master. Verificare lo stato presso OMA a ogni apertura, anche se la revisione coincide. |
| Revisione più recente disponibile | OMA pubblica una revisione firmata. Il decoder recupera automaticamente il delta o la revisione completa e controlla firma, identità del pacchetto, versione di partenza e integrità del risultato. Sostituisce la copia locale solo dopo la verifica. Un aggiornamento dei metadati può riutilizzare i master invariati. |
| File in sola lettura | Aggiornare una copia gestita dal decoder, mostrare la sua posizione e indicare che il file sorgente conserva la vecchia revisione. |
| Apertura offline o OMA irraggiungibile | Con firma locale valida mostrare soltanto la scheda pubblica della revisione presente: titolo, crediti pubblici, copertina incorporata disponibile e link consultabili come indirizzi. Indicare “Offline · revisione N”. Nessuna attestazione di validità corrente. |
| Connessione persa o ripristinata a file aperto | Alla perdita rilevata chiudere la vista privata, interrompere flussi protetti e rilasciare chiavi e dati decifrati temporanei. Al ritorno della rete ripetere verifica e aggiornamento prima di riaprire il privato. Mentre il player resta aperto, recepire le notifiche OMA o ricontrollare periodicamente la revisione. |
| Firma o integrità errata, pacchetto revocato, aggiornamento interrotto | Segnalare distintamente l'esito. Un file alterato o revocato non può apparire verificato. In caso di interruzione conservare l'ultima copia integra e riprovare, mantenendo chiusa la parte privata finché OMA non conferma lo stato corrente. |

Il decoder concede accesso privato solo con server raggiungibile, sessione valida e autorizzazione corrente per oggetto e documento. Anche il titolare verificato già autenticato vede solo il pubblico quando è offline. Vietare nel decoder cache offline di chiavi riutilizzabili, contratti, importi, split o master in chiaro. Questa regola riguarda il decoder; un download in chiaro già completato dall'utente è una copia separata.

## Storia delle revisioni

Il server conserva per ogni emissione ID pacchetto, numero di revisione, riferimento alla precedente, istante di emissione, motivazione, autore e decorrenza delle variazioni. La storia completa dei diritti è privata; la vista pubblica espone i soli dati pubblicabili. Una revisione annullata o corretta rimane identificabile. Riaprire un vecchio file mostra la versione corrente senza riattivare permessi scaduti. L'aggiornamento della copia del destinatario avviene al contatto con OMA.

## Accordi per territorio

Ogni revisione ricostruita contiene nel suo perimetro privato la mappa completa degli accordi territoriali del repertorio incluso. Il pacchetto leggero può referenziare record versionati protetti. Un delta di altro tipo deve conservare tutti gli accordi invariati. Usare relazioni uno-a-molti: oggetto, tipo di diritto e uso, territori inclusi ed esclusioni, concedente, editore e sub-editore o licenziatario, quote applicabili, date, esclusiva, facoltà di subdelega, contratto/versione e stato. Per una subdelega riferire anche il mandato a monte. Distinguere gestione diretta documentata, accordo confermato, diritto contestato e copertura sconosciuta. Segnalare sovrapposizioni incompatibili su stesso diritto/uso, periodo e territorio. Non attribuire automaticamente un territorio scoperto a un accordo generico. Conservare il dettaglio originario dei gruppi territoriali e delle esclusioni per ogni revisione.

## Prove di accettazione

1. Aprire online una copia corrente come anonimo: verificare la chiamata a OMA e l'esito. Ripetere dopo revoca della medesima revisione.
2. Partire dalla revisione 3, ricevere la 5, simulare un'interruzione durante l'aggiornamento e ripetere con successo. La sostituzione è atomica, lo storico mantiene 3, 4 e 5 e il master invariato conserva il proprio digest.
3. Aprire offline dopo avere letto un contratto online. Ripetere togliendo la connessione a documento aperto. Restano visibili soltanto metadati pubblici, copertina disponibile e link; la riconnessione rivaluta anche un permesso revocato nel frattempo.
4. Usare una sola opera con sub-editore A in Francia, B in Belgio, gestione diretta documentata in Italia e nessuna informazione per il Lussemburgo. Collegare un distinto licenziatario master in Francia. Cambiare soltanto il mandato belga con decorrenza futura: l'esportazione completa e quella leggera devono ricostruire tutte le posizioni, prima e dopo la decorrenza.
5. Introdurre una seconda esclusiva editoriale francese incompatibile: mostrare il conflitto agli autorizzati senza duplicare la quota o il compenso. Ripetere su un file in sola lettura e distinguere chiaramente copia sorgente e copia aggiornata.

## Autorizzazione sul master

Per concedere ascolto o download, il soggetto Premium deve avere la facoltà documentata sullo specifico master per titolarità o delega territoriale attiva. Controllare uso, formato, destinatario, territorio e scadenza sia alla concessione sia all’accesso. Il download richiede un account. Provare utente Premium con sola quota editoriale, FR valido/BE escluso, MP3 ammesso/WAV escluso e delega revocata. Lo stato della controversia si consulta solo online nel perimetro del caso.
