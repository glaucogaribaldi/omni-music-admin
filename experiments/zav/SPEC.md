# Decisioni di prodotto · ZAV 0.1

## Emissione e identità

Solo OMA può emettere e validare una revisione ufficiale. Prima della firma devono passare entrambi i controlli, DDEX ERN e CWR, sui messaggi completi di quella revisione. Anche un aggiornamento leggero deve superare i controlli sullo stato risultante. Conservare profilo, strumento, versione, esito e digest dei byte controllati. Assenza del validatore, esito incerto o messaggio modificato dopo il controllo mantengono il lavoro in bozza. Separare autenticità dell'emissione, provenienza OMA/API, accettazione del partner/collecting e stato di ciascuna dichiarazione.

Un ID stabile identifica il pacchetto, una revisione identifica lo snapshot, un digest identifica i byte. Un aggiornamento riferisce la revisione di partenza. Offline il decoder mostra solo la scheda pubblica della copia verificabile localmente, anche a un titolare già autenticato. Online contatta subito OMA a ogni apertura, verifica anche le copie correnti e aggiorna automaticamente quelle superate. La storia del mandato deve riportare attore, organizzazione, documento e versione, data di registrazione e decorrenza. Prima implementazione prevista con eventi firmati e riferimenti alla revisione precedente.

## Contenuto e scambio

- Separare asset audio, registrazione, opera, partecipante e release. Prevedere più registrazioni per opera e più opere per registrazione. Conservare ID OMA, ISRC, eventuale ISWC, IPI e UPC/EAN, titoli originali, crediti e ruoli. Ogni ingresso in tracklist associa release, registrazione, disco e posizione.
- Pacchetto completo con uno o più WAV/FLAC originali cifrati, 44,1 kHz, 16/24/32 bit secondo il formato. Preservare WAV float. Esportazione originale identica byte per byte e conversioni distinte per formato autorizzato. Il pacchetto leggero scambia dati e riferimenti agli asset già noti. Misurare entrambi e un aggiornamento di solo mandato.
- Conservare DDEX per release e CWR per opere, circoscritti al destinatario, inclusi campi editoriali, quote e mandati. Esporre export utilizzabili da un partner straniero che usa un gestionale diverso. Distinguere autore, editore, sub-editore, AIE con ruolo/strumento, produttore artistico e fonografico. Mappare RDR-N o tracciati delle collecting dichiarando copertura e controlli reali.
- Collegare profili artista e brano Spotify/Apple Music, video YouTube e fonti OMA. Escludere popolarità e mercati Spotify. I territori contrattuali derivano dalle licenze. Cover per release con questa priorità: materiale della label incorporato, aggiornamento automatico Spotify per release identificata, recupero manuale se la fonte viene meno. Mostrare online con attribuzione e link, incorporare immagini API quando la redistribuzione è autorizzata. Proteggere le correzioni manuali dagli aggiornamenti automatici.

## Permessi concordati

| Utente | Operazioni |
|---|---|
| Anonimo | Decoder gratuito per macOS, Windows, Linux. Drag-and-drop locale, metadati pubblici, cover disponibili, autori, produttori, link DSP. Riproduzione di una copia di ascolto solo se abilitata. |
| Account gratuito | Richiesta di verifica o delega. Download nominativo nei soli formati concessi. |
| Avente diritto verificato con account | Intera catena, tutte le quote e contratti pertinenti al repertorio a cui partecipa, con accesso audio verificato separatamente per il master. Calcolare il perimetro per opera e registrazione anche nei pacchetti multitraccia. |
| Premium con poteri sul master | Per concedere ascolto o download, il soggetto Premium deve avere la facoltà documentata sullo specifico master per titolarità o delega territoriale attiva. Controllare uso, formato, destinatario, territorio e scadenza sia alla concessione sia all’accesso. Il download richiede un account. |
| Piano OMA da 13 tracce in su | Creazione, importazione nel proprio catalogo, esportazione e download del pacchetto dal gestionale. L'inoltro e l'apertura del file ricevuto sono liberi. |

Contratti e rendiconti privati come allegati cifrati nel pacchetto completo o riferimenti opachi nel leggero, con login e verifica lato server. DDEX/CWR integrali possono contenere dati privati. Al destinatario di un nuovo mandato esporre i termini necessari alla decisione anche prima dell'accettazione. La delega al download è un'operazione distinta dal mandato. La revoca interessa gli accessi futuri.

## Caso di accettazione commerciale

Proposta da editore italiano → accettazione del sub-editore per FR/BE/LU → decorrenza → importazione nel nuovo catalogo → proroga editoriale → scadenza separata della licenza master. Supportare rifiuto, revoca, conflitto e subdelega ove prevista. Un secondo import deve essere idempotente. Presentare le differenze di una vecchia copia senza ripristinare diritti scaduti. Il destinatario deve poter leggere interfaccia e termini del flusso almeno in italiano e inglese.

## Identità, rendiconti e allegati privati

La [specifica di identità e rendicontazione](IDENTITA-E-RENDICONTI.md) definisce il percorso gratuito di verifica e i tre flussi economici, inclusi i contratti allegati e gli estratti per beneficiario.

## Decoder e copertura territoriale

Ogni revisione include la mappa privata degli accordi, delle esclusioni e dei sub-editori per territorio e diritto. Vedi [regole del decoder, storico e collaudi](DECODER-E-TERRITORI.md).

## Contestazioni

Per apertura Premium, inviti gratuiti, proposte e rettifiche vedere [contestazioni e sala trattative](CONTESTAZIONI.md). L’accettazione della funzione Premium abilita il contatto. Il nuovo split richiede l’approvazione distinta dei soggetti interessati.
