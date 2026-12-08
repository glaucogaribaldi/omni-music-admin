# Mappa di integrazione del formato ZAV in OMA

Questa è la mappa di progetto da usare insieme al [workflow in nove fasi](WORKFLOW-ZAV.md). Le strutture e le interfacce contrassegnate come previste sono consegne da costruire. Alla stesura, il punto di partenza OMA è `35ff733` e quello del laboratorio è `a215452`. Il codice ripetibile del laboratorio genera un archivio pubblico `.zavdraft` e proietta proposte e accettazioni sintetiche. Un risultato sul draft non certifica un’emissione ufficiale.

## Come attraversa OMA una revisione

```mermaid
flowchart TD
    A["Catalogo e asset OMA"] --> S["Snapshot per destinatario"]
    B["Accordi e registro territoriale"] --> S
    B --> L["Ledger e rendiconti"]
    L --> S
    S --> E["Validatore ERN per release"]
    S --> C["Validatore CWR per opere"]
    E --> G["Ricevute sulla stessa revisione"]
    C --> G
    S --> P["Scheda pubblica e allegati cifrati"]
    G --> I["Emittente OMA"]
    P --> I
    I --> R["Registro delle revisioni firmate"]
    R --> D["Decoder e reimport OMA"]
    U["Identità e permessi correnti"] --> D
```

La conoscenza del repertorio, la dichiarazione di un diritto, la verifica tecnica di un tracciato, l’approvazione commerciale e l’ACK di un partner hanno ciascuno una propria fonte e un proprio stato. L’emissione usa dati verificabili alla revisione selezionata. L’apertura privata e le deleghe usano i permessi correnti. Per una rettifica contabile conta il diritto efficace alla competenza originaria.

## Confini e dipendenze

| Componente | Base da ispezionare nel repo | Cosa creare e dipendenza operativa |
|---|---|---|
| Catalogo e migrazione | `backend/migrate_catalog.py`, `backend/publishing.py`, DB SQLite | Migrazioni incrementali, proiezioni per organizzazione, ID stabili e risoluzione dei conflitti. Per il collaudo usare copie riproducibili e storage temporaneo. |
| Distribuzione e publishing | `backend/ern.py`, `schemas/ddex-432/`, `backend/cwr_engine.py`, test distribuzione e CWR | Adattatori per destinatario, ricevute per ogni messaggio, validatori indipendenti e profili/versioni fissati con relative condizioni di utilizzo. `backend/cwr_sync.py` è il sincronizzatore dei registri Sheets. |
| Identità e contratti | `backend/auth.py`, `backend/server.py`, [moduli inglesi](agreement-forms.en.json) | Verifica titolare e rappresentanza, MFA per operazioni private, prove documentali isolate, firma/accettazione legata alla versione. Interfacce per verifica, firma e fatturazione con ambienti di prova. |
| Contabilità | `backend/royalty_engine.py`, `backend/import_statement.py` | Riutilizzare l’allocazione esistente dove applicabile. Estendere per dominio, valuta, competenza e documenti in cui figurano più beneficiari. |
| Archivio e chiavi | `backend/media_archive.py`, upload e archivio FTPS OMA | Storage per oggetti immutabili, digest, KMS/HSM emittente, chiavi dati distinte per allegato, librerie mantenute per COSE e cifratura autenticata. Credenziali e documenti di verifica in servizi separati. |
| Workstation e decoder | `frontend/`, `frontend/proxy.php`, `backend/server.py`, reader del laboratorio | API versionate, schermate OMA in inglese, decoder gratuito IT/EN per macOS, Windows e Linux. Librerie audio con supporto effettivo per codec e profondità dichiarati. Build, firma applicativa dove prevista e ambiente di test per ogni OS. |
| Metadata esterni | Catalogo OMA, fonte della label, integrazione Spotify | Cover per release, attribuzione, stato dell’abbinamento e diritti di redistribuzione. Fonti e link artista/brano separati per Spotify e Apple Music, video YouTube. Test ripetibili con risposte registrate sintetiche e prova separata dell’integrazione disponibile. |
| Manutenzione | [Procedura OMA esistente](../../openclaw/skills/oma-verifica/SKILL.md), OpenClaw e host amministrato | Inventario delle identità tecniche, interfaccia di manutenzione circoscritta a OMA, audit e recupero umano. L’identità di manutenzione viene costituita all’ultimo passaggio della fase 9. |

Fissare nel primo inventario versioni di runtime, librerie, codec, modelli di firma, profili DSP/collecting e modalità disponibili dei validatori. Per ogni servizio indicare responsabile, ambiente, credenziali tramite riferimento, timeout, retry, prova di disponibilità e comportamento in assenza. Un servizio simulato consente test di sviluppo; il verbale della relativa integrazione richiede una prova reale nell’ambiente dichiarato.

## Modello persistente previsto

Nomi logici da ricondurre alle tabelle OMA. Ogni relazione privata attraversa un confine di organizzazione soltanto per mandato o autorizzazione esplicita.

| Aggregato | Identità, vincoli e relazioni |
|---|---|
| Opera, registrazione, release, asset | ID OMA per ogni entità; legame opera–registrazione molti-a-molti; tracklist con release, disco, posizione e registrazione. Identificativi esterni con fonte e stato. Un digest identifica i byte del file. Due codifiche possono appartenere alla stessa registrazione. |
| Parte, rappresentanza, verifica | Persona/organizzazione, alias, IPI Base/Name, eventuali IPN e prefissi ISRC, ruoli e poteri con intervallo di validità. Candidati, esito motivato, fonte e contestazione. Ogni uso di un documento identità rimanda al servizio riservato. |
| Accordo e concessione | ID accordo e versione immutabile, hash del documento e degli allegati, proponente/pagante e controparti. Ogni riga lega oggetto, tipo di diritto, territorio incluso/escluso, esclusiva, titolare, mandatario, quote di titolarità/incasso, uso, decorrenza, termine, coda incassi, mandato a monte. Distinguere quota assoluta e percentuale della posizione. |
| Eventi e posizioni | ID evento univoco, versione attesa, tempo di registrazione e tempo di efficacia, attore autenticato, prova e correlazione. Proiezione ricostruibile alla data. Una correzione aggiunge un evento; una vecchia copia non annulla un evento successivo. |
| Pacchetto e revisione | ID permanente, revisione crescente, revisione precedente, profilo, digest del manifesto e oggetti, identificativo della chiave, stato di emissione/revoca. Aggiornamento del riferimento corrente tramite confronto con la versione attesa. Revoca con motivazione privata e stato pubblico minimale. |
| Ricevute e approvazioni | Chiave per revisione, standard, profilo, destinatario, messaggio e digest; strumento/versione, esito, diagnostica e istante. L’approvazione all’invio è legata a destinatario e byte esatti e si registra a parte. |
| Righe economiche | Fonte, lotto e ID riga, beneficiario, dominio master/NR produttore/NR AIE/publishing, valuta, territorio, competenza, data rendiconto, base, deduzioni, recuperi, quote e netto. Rettifica con riferimento all’originale. Quadratura per valuta e arrotondamento deterministico. |
| Contestazione e stanza | Perimetro oggetto/diritto/territorio/periodo/quota; partecipanti verificati, evidenze, canali, messaggi, proposta versionata, approvazioni, eventuale registrazione/istruzione contabile. Vedi [contestazioni e sala trattative](CONTESTAZIONI.md). |
| Accessi e artefatti | Piano, diritto verificato, oggetto, azione, formato, scadenza, concedente e revoca. Archivio privato e derivati circoscritti: PDF originale, eventuale estratto, file audio originale e conversioni sono risorse distinte. Tracciare decisione e motivo senza registrare i dati protetti nei log. |

## Formato e confine pubblico

Contenitore ZIP64 con profilo e regole di parsing pubblicati. Definire nel profilo i limiti di dimensione/numero di membri, i percorsi ammessi, la codifica, il comportamento con campi sconosciuti e i vettori di compatibilità. Prima di fidarsi del contenuto verificare versione, manifesto e digest. Lo snapshot completo incorpora master e allegati privati cifrati. Il leggero porta riferimenti opachi, digest e revisione di base sufficienti a ricostruire lo stesso stato, inclusa tutta la mappa territoriale autorizzata.

- **Pubblico.** ID pacchetto e revisione, cover pubblicabile corretta per release, titoli, crediti pubblici, ISRC/UPC disponibili, tracklist e link. Escludere nomi di contratto, beneficiari contabili, importi, quote, documenti di verifica e territori contrattuali.
- **Privato.** Manifesto privato e allegati cifrati separatamente. Snapshot dell’accordo, master, messaggi ERN/CWR completi e rendiconti possono avere destinatari differenti. Il permesso per la traccia 2 non sblocca la traccia 8. Un documento cumulativo richiede un estratto autorizzato.
- **Emittente.** Firma COSE_Sign1 sul manifesto che vincola byte e profilo, KMS/HSM con chiave di firma non esportabile, cifratura autenticata AES-256-GCM tramite libreria mantenuta. Definire nonce univoci per chiave, identificazione/rotazione chiavi, migrazione e recupero. Il decoder ha radici pubbliche fidate e accesso online autorizzato alle sole risorse consentite. Un download in chiaro già completato resta una copia distinta.
- **Commit di emissione.** Congelare lo snapshot, validare tutti i tracciati attesi, preparare e verificare oggetti e firma in staging, pubblicare revisione e puntatore corrente in transazione. Una coda persistente notifica i decoder dopo il commit. Chiavi di idempotenza per retry, pulizia degli oggetti provvisori e riconciliazione se storage e DB rispondono in tempi diversi.

## Contratti applicativi da implementare

I nomi indicano operazioni, da adattare al router OMA. Versionare gli schemi, documentare identità chiamante, input/output, errori ritentabili e conflitti. Ogni controllo di accesso deve valere anche via API diretta.

| Operazione | Input minimo | Output ed effetto osservabile |
|---|---|---|
| Verifica pubblica e sincronizzazione | ID, revisione locale, digest e profilo decoder | Stato corrente/revocato/sconosciuto, digest di destinazione e aggiornamento verificabile. Nessun upload del master. |
| Importa o emetti | Organizzazione, piano, perimetro, versione attesa, idempotency key | Anteprima differenze o job con stato, ricevute e revisione. Un retry restituisce lo stesso risultato. |
| Verifica titolare / apri privato | Sessione, organizzazione rappresentata, oggetto, risorsa, azione/formato | Richiesta, conferma o rifiuto motivato; autorizzazione breve e rivalutata sul server. Controllo distinto per ascolto, originale, conversione, contratto e rendiconto. |
| Proponi / conferma / rifiuta | Versione dei termini, parti, allegato, digest, chiave operazione | Ricevute delle parti, evento con efficacia, addebito al proponente una volta sola. Nuovi termini invalidano le vecchie conferme. |
| Apri caso / proponi / dai via libera | Premium per apertura, parti verificate, perimetro e digest della proposta | Stanza privata, conferme di tutti gli interessati, registrazione unica, eventuale rettifica e nuova revisione. |
| Importa rendiconto / rettifica | Lotto, righe sorgente, periodo, fonte e valuta | Attribuzioni, sospesi, quadrature e revisione privata. Approvazione umana per chiusure effettive. |
| Manutenzione privilegiata | Identità agente dedicata, azione OMA ammessa, versione attesa, approvazione ove richiesta | Audit indipendente, esito, stato precedente e prova di recupero. Identità e permessi dei processi applicativi separati da quelli dell’agente. |

Regole di dominio complete: [prodotto](SPEC.md), [decoder e territori](DECODER-E-TERRITORI.md), [identità e rendiconti](IDENTITA-E-RENDICONTI.md), [sette accordi](agreement-forms.en.json). In caso di una release incompleta il catalogo resta lavorabile in bozza; l’estensione ufficiale richiede il doppio controllo sull’intera revisione.
