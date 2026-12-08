# Integrare ZAV in OMA · workflow definitivo in nove fasi

Mandato operativo per OpenClaw. Seguire le fasi 1–9 nell’ordine indicato. La [mappa tecnica](MAPPA-ZAV.md) definisce oggetti, dipendenze esterne e contratti applicativi. I nomi S0–S6 delle [schede di dettaglio](TASKS.md) sono riferimenti storici. La numerazione di questo documento governa l’esecuzione, inclusa l’ultima azione di consegna.

## Protocollo comune di backtest

Un backtest rigioca un input congelato alla data scelta e confronta l’esito con un risultato atteso preparato prima del run. Usare orologio iniettabile, DB temporaneo, identità sintetiche e ambiente senza recapito a destinatari reali. Congelare fixture, SHA del codice, versioni di schema e validatore, timezone, valuta e regole di arrotondamento. Eseguire ogni scenario su installazione pulita e su copia migrata, dove applicabile; ripetere sullo stesso stato per individuare duplicati e su un secondo ambiente per la riproducibilità.

In fase 1 creare il runner proposto `python3 -m zav_backtest --phase N --fixture catalogo-it-fr --as-of YYYY-MM-DD --out DIRECTORY`, o documentare un equivalente unico. Il comando è una consegna da implementare. Deve uscire con errore se fallisce una condizione obbligatoria e separare prove simulate, integrazioni reali e dipendenze indisponibili. Per ogni fase produrre un verbale con scenario, input/digest, atteso, osservato, scostamento, causa, fix/commit, rerun e tempi. Conservare output privati fuori da Git. Un singolo caso fallito impedisce di chiudere quella fase. Correggere e ripetere test mirati e regressioni coinvolte; le prove bloccate restano aperte.

### Dataset condiviso e risposte attese

- **Catalogo.** Una registrazione in WAV e FLAC, singolo traccia 1 e album traccia 7 con UPC e cover differenti; traccia 8 con altro avente diritto. Aggiungere opera priva di ISWC, medley con due opere e una seconda registrazione della stessa opera. Usare anche catalogo legacy con identificativi incompleti.
- **Tempo e territorio.** Mantenere la fixture del laboratorio FR/BE/LU. Aggiungere una variante con sub-editore A in FR, B in BE, gestione diretta documentata in IT, LU sconosciuto. Licenza master FR fino al 31/12/2027 e mandato editoriale FR fino al 31/12/2028. Al 01/01/2028 il master è scaduto, il publishing è attivo. Una modifica belga non cambia la posizione francese.
- **Quote e importi.** Il 25% della posizione del 40% trasferisce 10 punti. Su 100,00 EUR di base netta ripartita 80/20 devono risultare 80,00 e 20,00 EUR. Uno storno della medesima riga riporta a zero il saldo relativo. Una seconda vendita con un diverso ID sorgente deve restare conteggiata. Preparare separatamente dati NR produttore, AIE e publishing.
- **Personaggi e dispositivi.** Anonimo, utente gratuito non verificato, autore verificato, interprete senza IPI, label Premium, delegato audio, partner estero gratuito, amministratore umano, agente operativo. Tre OS desktop; rete disponibile, OMA indisponibile, rete persa durante lettura, supporto in sola lettura.

## Fase 1 — Fissare baseline, ambiente e prove

**Dipendenze.** Checkout OMA e branch del laboratorio, Python, SQLite, copie temporanee, accesso in lettura ai componenti censiti nella mappa. Confrontare con il nuovo main prima di integrare cambiamenti. Registrare divergenze, schema DB effettivo e provenienza del seed.

**Costruire.** Inventario eseguibile di dipendenze e feature, fixture e risultati attesi versionati, runner di backtest e convenzione dei verbali; ambiente di staging con firma di test distinta da produzione, archivi effimeri e provider esterni di prova. Registrare quali componenti oggi restituiscono dati reali, demo o stati di attesa.

**Backtest BT01.** Dalla radice eseguire `python3 -B -m unittest discover -s tests -v`; poi, da `experiments/zav/`, `python3 -B demo.py` e `python3 -B -m unittest -v`. Registrare conteggi effettivi e prerequisiti mancanti. Ricreare il DB dal seed e confrontare inventario, tracklist e date con l’oracolo. Ripetere da ambiente pulito.

**Uscita.** Baseline con commit, comandi, esiti e matrice dipendenze. Misurare tempi e pesi iniziali. Qualunque regressione preesistente deve essere riproducibile e risolta per il percorso interessato.

**Pilota esterno: Dischi Sotterranei.** Il partner ha già compilato il questionario di ricostruzione del catalogo. Con il referente individuare un campione di circa dieci opere/registrazioni, usando le risposte esistenti senza richiedere nuovamente gli stessi dati. Confermare i ruoli: il partner è il destinatario pilota; il sub-editore francese resta una persona di test, salvo riscontro effettivo. Concordare in privato campione e modalità. Registrare sul flusso attuale tempo fino all’import utilizzabile, campi reinseriti, anomalie e chiarimenti. Conservare risposte, contratti e dati identificativi fuori dal repo. In Git usare fixture sintetiche equivalenti. Se la prova non ha ancora avuto luogo, indicare “pilota da eseguire”.

## Fase 2 — Integrare il modello musicale e la storia

**Dipendenze.** Fase 1, migrazioni OMA e fixture con opere, registrazioni e release. Riutilizzare le entità esistenti prima di aggiungere tabelle.

**Costruire.** Migrazioni additive, tabelle/relazioni della mappa, identificativi immutabili, cronologia a doppia data, vincoli e indici per oggetto, organizzazione, periodo e territorio. Definire stati di diritto mancante, dichiarato, confermato, contestato, scaduto. Introdurre snapshot e versione attesa. Collegare i dati legacy con anteprima dei match, conflitti e revisione umana. Preparare backup verificato e procedura di ritorno alla copia precedente.

**Backtest BT02.** Confrontare prima/dopo conteggi, relazioni, quote e importi per cliente. Migrare due volte, importare di nuovo il catalogo con lo stesso ISRC sulle due release; verificare una registrazione con entrambe le posizioni corrette. Il medley conserva due opere senza raddoppiare il master. Un omonimo o un ISWC mancante conserva la propria identità. Ripristinare la copia precedente e confrontare i totali con la baseline.

**Uscita.** Schema, dizionario dei campi, mappa di migrazione, prova di ripristino e report delle sole differenze previste.

## Fase 3 — Validare i messaggi musicali per partner

**Dipendenze.** Fase 2, backend ERN/CWR, profili e strumenti indipendenti installati o accessibili. Identificare versioni, licenze e disponibilità di Curve Toolkit e DataArt Validator o equivalenti documentati; registrare esattamente il controllo eseguito. Un XSD prova soltanto i vincoli che esprime.

**Costruire.** Snapshot autorizzato per destinatario. Generare ERN 4.3.2 per le release e CWR 2.2 autonomo per le opere; gestire batch, NWR/REV, ricezione e correlazione degli ACK. Conservare una ricevuta per ciascun messaggio atteso. Aggiungere adattatori separati per RDR-N o formati collecting, MWN ove supportato e ingestione DSR quando disponibili dati reali di utilizzo; tracciare perimetro e copertura. Approvazione OMA per l’invio associata a versione, byte e destinatario.

**Backtest BT03.** Provare tutto valido, solo ERN errato, solo CWR errato, validatore indisponibile, ricevuta mancante per la seconda release, digest cambiato dopo il controllo, ACK riferito a un batch differente. Solo il primo insieme completo diventa pronto per la firma. Verificare che un destinatario non riceva altre opere del lotto e che la mancanza di un record NR non venga interpretata come piena titolarità.

**Uscita.** Messaggi sintetici riproducibili, ricevute indipendenti e matrice validatore/profilo. Documentare separatamente accettazione tecnica e accettazione da parte di un partner.

## Fase 4 — Emettere e aggiornare pacchetti autentici

**Dipendenze.** Fasi 2–3, archivio, servizio di chiavi e librerie di firma/cifratura. Usare chiavi di prova nella suite. Il servizio emittente è l’unico principal applicativo autorizzato alla firma ZAV.

**Costruire.** Schema pubblico/privato, manifesto e vettori di lettura, emissione completa e leggera, API stato/delta, archivio revisioni e revoche. Integrare l’emissione nella workstation dietro abilitazione di staging. Conservare gli originali WAV e FLAC 44,1 kHz, 16/24/32 bit nelle combinazioni compatibili; distinguere WAV PCM e float. Applicare verifiche sulle dimensioni e sugli hash degli asset. Riutilizzare un blob invariato tramite riferimento verificato. Separare anteprima autorizzata, originale e conversioni.

**Backtest BT04.** Round-trip byte per byte degli originali; più file audio e più registrazioni. Alterare una copia sintetica della cover o del manifesto: verifica fallita. Revocare una chiave di test e controllare il comportamento di vecchie revisioni secondo la politica documentata. Simulare arresto tra generazione e pubblicazione, retry e due emissioni concorrenti: una sola revisione corrente, nessuna emissione parziale. Misurare byte di completo, leggero e delta di solo mandato; in quest’ultimo devono transitare zero byte di master.

**Uscita.** Due file ufficiali di **ambiente test**, specifica versionata, ricevute, log di rotazione/ripristino e misure dei tre pacchetti.

## Fase 5 — Verificare titolari, accordi e passaggi di catalogo

**Dipendenze.** Fasi 2–4, identità OMA, archivio riservato, provider di verifica/firma e billing in ambiente di test, [dizionario dei sette moduli](agreement-forms.en.json).

**Costruire.** Accesso gratuito anonimo/pubblico e registrazione gratuita dei destinatari. Persona fisica con documento, IPI/alias per autori ed editori e prova alternativa per interpreti, incluso IPN se disponibile. Per società verificare rappresentanza, IPI/prefissi pertinenti, cinque titoli con split ed evidenza indipendente; prevedere revisione su repertorio più piccolo. Il diritto verificato per oggetto abilita catena, quote e contratti pertinenti. Per concedere ascolto o download, il soggetto Premium deve avere la facoltà documentata sullo specifico master per titolarità o delega territoriale attiva. Controllare uso, formato, destinatario, territorio e scadenza sia alla concessione sia all’accesso. Il download richiede un account.

Implementare i sette form inglesi per royalty split, distribuzione, licenza master, cessione master, publishing split/assignment, sub-publishing e mandato NR. Per accordi storici caricare l’originale e confermare la trascrizione; per nuovi accordi confermare o firmare gli stessi termini versionati. Registrare rifiuto, nuova proposta, subdelega, proroga, revoca e scadenza. Agganciare prezzo e incasso al proponente, destinatario gratuito. Versionare il contratto con il provider di pagamento e riconciliare callback e retry con un solo addebito. Rendere esplicita la gestione degli esiti di pagamento incerti. Riapplicare disponibilità di quota e conflitti territoriali al commit. L’accettazione non anticipa la decorrenza.

**Backtest BT05.** Simulare persona omonima e società con split copiati, autore verificato traccia 2, batterista senza IPI, delegato MP3 e partner con mandato territoriale. Controllare le stesse operazioni da UI e API. Eseguire i sette form e i due percorsi contrattuali. Verificare 40% × 25%, due pretendenti simultanei, termini cambiati dopo la prima firma, accettazione ripetuta, callback doppio, una sola fattura/addebito all’iniziatore. Ricostruire mappa FR/BE/IT/LU dopo aggiornamento leggero. Il destinatario gratuito può accettare, mentre import/export nel gestionale seguono la soglia del piano 13 tracce.

**Uscita.** Matrice ruolo/oggetto/azione, ricevute di prova, storico prima/dopo, verifica dell’isolamento tra repertori e quote.

## Fase 6 — Gestire contestazioni e sala trattative

**Dipendenze.** Fasi 2, 4 e 5. Riutilizzare identità, poteri e accettazione versionata. Creare stanza privata, relay di posta, chat in tempo reale, stati della pratica e riferimento al ledger della fase 7. Le regole complete sono in [contestazioni e sala trattative](CONTESTAZIONI.md).

**Costruire.** Adesione esplicita e necessaria alla reperibilità per chi sceglie Premium, apertura Premium, partecipazione gratuita delle controparti verificate. Identificare tutte le parti interessate e circoscrivere opera o master, tipo di diritto, territorio, periodo e quota. Offrire chat, notifiche/risposte via mail, confronto live e approvazione diretta della proposta versione per versione. OMA registra le decisioni delle parti; per una cessione applica i controlli contrattuali della fase 5. La chat non trasferisce diritti.

**Backtest BT06.** Con due rivendicazioni sui medesimi 10 punti in Belgio, verificare sia apertura senza blocco automatico, sia sospensione documentata dei soli 10 punti. Provare controparte gratuita, silenzio, rifiuto, partecipante mancante, doppio clic e controproposta che invalida le precedenti conferme. Verificare che un accordo futuro lasci in sospeso il periodo storico e che un accordo retroattivo generi l’istruzione di rettifica attesa. Provare l’interfaccia col ledger usando la fixture; ripetere sul ledger reale in BT07. Nessuna decisione unilaterale di OMA o di oma-master.

**Uscita.** Stato del caso e storico riproducibili, consensi distinti dalle approvazioni delle proposte, verbale dei dinieghi e delle revisioni. Al termine effettuare con il pilota una prima prova guidata del passaggio usando un prototipo, prima di completare i tre client desktop; raccogliere difficoltà e correggere il percorso.

## Fase 7 — Collegare royalties, connessi, publishing e documenti

**Dipendenze.** Fasi 2, 4, 5 e 6, motore royalties, righe sorgente riproducibili e contratti efficaci. La conversione di utilizzi e importi si basa sul profilo della fonte.

**Costruire.** Importatori per fonte con chiavi di deduplica, ledger separato per master, NR produttore, NR AIE e publishing, quadratura per valuta, recuperi e storni. Conservare base lorda/netta, trattenute, beneficiario, periodo d’utilizzo e rendicontazione, saldo, importo maturato/approvato/liquidato. Produrre estratti protetti per beneficiario o mandato e documenti pertinenti per oggetto. Collegare gli allegati cifrati alla revisione ZAV; nel leggero usare riferimenti protetti. Per la chiusura reale mantenere l’approvazione di Giacomo.

**Backtest BT07.** Ripetere import del lotto e chiusura di prova: nessuna seconda contabilizzazione. Una vendita attribuita all’ISRC presente su singolo e album conserva un solo importo. Verificare 80/20, centesimi residui, più valute e storno. Ricevere a marzo il conguaglio master di novembre sulla licenza scaduta a dicembre: applicare la competenza originaria. Controllare NR produttore/AIE e publishing separatamente. Su un documento cumulativo l’estratto non deve esporre righe di altri beneficiari.

**Rigioco della sala trattative.** Su 100 EUR con 10 EUR in sospeso, approvare la rettifica retroattiva 6/4 e riconciliare il lotto: 90 EUR certi, 6 e 4 attribuiti, sospeso zero, nessun duplicato. Con sola denuncia senza base di sospensione, nessun movimento contabile.

**Uscita.** Riconciliazione verificabile sorgente → riga → diritto → beneficiario → estratto, con differenza zero per valuta dopo gli arrotondamenti espliciti. Ogni importo sospeso ha motivo e provenienza.

**Estensione NFT di fase 7.** Prima della chiusura eseguire [7A + 7B e BT07-NFT](FASE-07-NFT.md). Il backtest contabile resta obbligatorio e distinto dalla prova blockchain. Registrare risultati e ambiente nel checkpoint FASE-07 e fermarsi.

## Fase 8 — Connettere workstation, decoder e distribuzione della release

**Dipendenze.** Fasi 3–7, risolutore delle revisioni raggiungibile, client desktop, credenziali API test e host di collaudo per ogni OS.

**Costruire.** Flussi di authoring/import in OMA e client gratuito macOS, Windows, Linux. Drag-and-drop, doppio clic, vista IT/EN, player, informazioni pubbliche, inviti, revisione corrente, diritti e formati privati. Verificare presso OMA ogni apertura online, anche anonima e a revisione corrente; controllare aggiornamenti durante la sessione. Download differenziale con sostituzione atomica o copia gestita su supporto in sola lettura. Disconnessione: chiudere il privato, interrompere flussi protetti e invalidare i dati temporanei. Copertina per release: caricamento label, fallback Spotify conforme, caricamento manuale se la fonte viene meno. Mostrare chiaramente stato offline, revisione locale e indisponibilità del servizio.

Preparare distribuzione applicativa, osservabilità priva di dati sensibili, backup e ripristino di DB/oggetti/riferimenti a chiavi; provare compatibilità del reader dopo upgrade. Misurare apertura pubblica, sincronizzazione, consumo di memoria e dimensioni su una fixture piccola e una di volume dichiarato. Documentare soglie operative misurate sul dispositivo/connessione identificati.

**Backtest BT08.** Eseguire su ciascun OS: apertura offline anonima e da titolare già autenticato; riapertura di copia corrente revocata; salto r3→r5, interruzione, retry e supporto read-only; vecchio decoder su profilo sconosciuto; perdita rete con contratto aperto; delega MP3 scaduta durante la sessione. Provare due cover sullo stesso ISRC, API temporaneamente giù e cover manuale persistente. Eseguire ripristino di una revisione ed esercizio di ritorno alla release applicativa precedente senza riabilitare diritti scaduti.

**Uscita.** Build identificata per OS, risultati e misure per piattaforma, manuale operativo e ambiente di staging pronto per una prova completa da utente.

## Fase 9 — Simulare l’esperienza completa, correggere, riferire e consegnare l’amministrazione

**Dipendenze.** Tutte le uscite precedenti, release candidata congelata, inventario delle identità amministrative, ambiente equivalente per provare la consegna dei privilegi e disponibilità del proprietario umano per le operazioni reali di sua competenza.

**9A · Simulazione integrale della UX.** Partire da account nuovi e decoder appena installati. Seguire in ordine il [copione di collaudo finale](COLLAUDO-E-CONSEGNA.md). Usare i normali punti di ingresso e osservare esiti, testi, permessi, attese e recupero dopo errori. Includere proposta→firma→decorrenza→incassi→scadenza. Coprire tutti i moduli, ruoli e OS e confrontare le risposte UI con DB, registro e ricevute.

**Pilota comparativo.** Ripetere con Dischi Sotterranei sul medesimo campione il percorso manuale e quello ZAV fino all'import nel gestionale del partner. Chiedere di indicare senza assistenza repertorio, territorio, quota e decorrenza. Confrontare tempi, reinserimenti, anomalie e richieste di chiarimento con la fase 1, indicando limiti del confronto. Registrare separatamente replay sintetico e risultato osservato dal partner.

**9B · Correzioni e backtest BT09.** Aprire un difetto riproducibile per ogni differenza con atteso, impatto e scenario. Correggere alla fonte, aggiungere una regressione dove serve, ripetere caso e fasi coinvolte, poi ripartire da snapshot pulito e ripetere l’intero viaggio. Nessuna chiusura con difetti aperti che alterano accessi, soldi, integrità, mandati o doppia validazione. Conservare evidenze prima e dopo.

**9C · Report finale delle funzioni.** Scrivere il report sulla build corretta usando la matrice del copione. Coprire anche funzioni parziali o bloccate. Proporre miglioramenti ordinati per impatto, costo e dipendenze. Il verdetto su una funzione nasce dalle prove; il rapporto distingue eventuali decisioni di go-live del proprietario. Chiudere il report funzionale prima di costituire l’agente.

**9D · Ultima operazione: costruire e rendere operativo OMA Master.** Applicare il [protocollo di consegna](COLLAUDO-E-CONSEGNA.md#consegna-finale-a-oma-master) nell’ordine indicato. Dopo verifica su staging, trasferire la manutenzione al solo agente dedicato con privilegi amministrativi su OMA; gli altri agenti restano senza capacità di cambiare il sistema attivo. Conservare la possibilità di recupero umano e le approvazioni di dominio. Come parte del passaggio, allegare al report la ricevuta della prova positiva, dei dinieghi e del recupero. Nessuna ulteriore fase segue il passaggio.
