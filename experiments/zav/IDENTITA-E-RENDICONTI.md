# Identità, contratti e rendiconti nel .zav

Specifica funzionale del laboratorio. I modelli eseguibili del profilo zav-draft/0 restano una demo pubblica. NR indica i diritti connessi sul fonogramma.

## Dal profilo al repertorio

```mermaid
flowchart TD
    P["Persona fisica"] --> I["Documento e verifica del titolare"]
    G["Persona giuridica"] --> V["Registro imprese e poteri del rappresentante"]
    I --> E["Evidenze pertinenti al ruolo"]
    V --> E
    E --> C["Candidati per opera o registrazione"]
    C --> D{"Diritto documentato?"}
    D -->|Sì| A["Accesso gratuito al perimetro confermato"]
    D -->|Incerto| R["Revisione e richiesta di prova"]
    R -->|Nuova evidenza| C
```

La registrazione è gratuita. Distinguere account, identità verificata, rappresentanza di un'organizzazione e diritto su un oggetto. Per autori ed editori raccogliere IPI e società, distinguendo IPI Base, numeri nome e pseudonimi. Offrire revisione documentale quando il codice manca. Per un interprete o esecutore accettare IPN, attestazione della collecting o conferma documentata del produttore sulla registrazione. Per una società richiedere denominazione, paese, numero di registro, identità del richiedente e poteri verificabili da registro o delega. IPI e prefissi ISRC assegnati sono pertinenti ai rispettivi ruoli. Acquisizioni e licenze richiedono riscontro contrattuale.

Nel percorso ordinario la società presenta almeno cinque opere o registrazioni con split, tipo di diritto, periodo e territorio. Controllare almeno una prova indipendente pertinente al repertorio dichiarato. Per un soggetto con meno di cinque titoli si propone un percorso manuale su tutto il repertorio disponibile e documento firmato o conferma indipendente. La verifica del campione conferma la richiesta di accreditamento. L'abilitazione di altri titoli richiede un titolo che li copra, anche un unico mandato con allegato di repertorio. Considerare i match automatici proposte. Tenere traccia di omonimie, contestazione, correzione, verifica, fonte e data.

## Dal file al documento

```mermaid
flowchart TD
    C["Catalogo OMA e tracciati"] --> V["Verifica ERN e CWR"]
    F["Righe master, NR, publishing"] --> Q["Quadratura e approvazione"]
    K["Contratti e mandati versionati"] --> M["Emissione e firma OMA"]
    V --> M
    Q --> M
    M --> Z["ZAV completo o leggero"]
    Z --> P["Scheda pubblica offline"]
    Z --> L["Login e controllo online del diritto"]
    L --> A["Contratti pertinenti e rendiconto circoscritto"]
```

Nella modalità completa il pacchetto contiene contratti e rendiconti come allegati cifrati distinti, inclusi indice e metadati privati. Nella leggera contiene riferimenti opachi alla versione, integrità verificabile e recupero dopo il login. Verificare chi può leggere ogni allegato e riga prima di consegnare chiavi o download. Un allegato multi-repertorio richiede estratto circoscritto o versione oscurata distinta dall'originale firmato; servire l'originale integrale solo quando tutto il suo perimetro è accessibile. Dati di onboarding e copie dei documenti di identità rimangono nel servizio separato, con accessi tracciati e conservazione motivata e limitata. Usare autenticazione a più fattori per documenti e rendiconti privati.

Il titolare verificato vede l'intera catena, le quote e i contratti pertinenti all'oggetto. Per l'accesso economico il criterio proposto è il rendiconto di competenza del beneficiario o del mandato che amministra. Un permesso audio, anche Premium, non abilita rendiconti o contratti. Dopo una scadenza, valutare separatamente diritti correnti e accesso ai documenti storici spettanti. Ogni accesso privato nel decoder richiede OMA online. Un file estratto dopo autorizzazione può restare in possesso del destinatario.

## Registrazione contabile

| Flusso | Chiave e fonte | Attribuzione |
|---|---|---|
| Royalties master | Registrazione, release ove disponibile, distributore/DSP | Licenza master, territorio, periodo e beneficiario |
| NR produttore e AIE | Fonogramma, collecting, mandato e ruolo | Distinguere posizione produttore e posizione di ogni artista interprete o esecutore |
| Publishing | Opera, fonte, diritto editoriale e territorio | Autore, editore o sub-editore e quote applicabili alla competenza |

Conservare ID del lotto e della riga, fonte, periodo di utilizzo/competenza e di rendicontazione, valuta originaria, eventuale cambio, lordo, trattenute, base di calcolo, quota, recuperi, netto e stato. Controllare duplicati di fonte, quadratura dei totali per valuta e arrotondamenti. Distinguere importo maturato, approvato e liquidato. Nessun movimento di denaro deriva dalla sola apertura del pacchetto. Per una rettifica collegare storno e riga originaria, mantenendo lo storico. Le integrazioni con le collecting possono usare estratti documentali se manca una fonte interoperabile.

## Prove di accettazione per S3, S4 e S6

- Un autore con IPI valido ma identità incerta e una società con cinque split copiati non ottengono dati privati. Un esecutore senza IPI può essere verificato sul proprio fonogramma.
- Un editore con mandato allegato associa le opere in blocco. Le registrazioni collegate sono navigabili, mentre i diritti master e AIE sono valutati separatamente.
- Su un file con due titoli, un avente diritto del primo riceve l'intera catena pertinente e il proprio estratto. Un PDF contrattuale o rendiconto cumulativo con un secondo titolo non autorizzato viene servito in forma circoscritta.
- Riesportare un completo e un leggero della stessa revisione. Entrambi risolvono gli stessi allegati autorizzati. Provare utente anonimo, registrato non verificato, titolare e terzo con sola delega audio.
- Una vendita appartiene a un ISRC uscito sia su singolo sia su album. Dimostrare che la presenza nelle due tracklist non raddoppia la riga della fonte. Le vendite realmente distinte restano distinte.
- Mandato editoriale FR/BE/LU e licenza master con scadenze diverse. Una rettifica ricevuta a gennaio su sfruttamenti di dicembre va attribuita secondo contratto e competenza, anche dopo la scadenza della licenza. Un'operazione NR non utilizza automaticamente lo split editoriale.

## Riferimenti

- [CISAC · IPI](https://www.cisac.org/services/information-services/ipi)
- [IFPI · ISRC e titolarità](https://isrc.ifpi.org/why-use-isrc/ownership)
- [SCAPR · International Performer Number](https://www.scapr.org/wp-content/uploads/2025/07/SCAPR-Public-Report-2025-v2.pdf)
- [GDPR · artt. 5, 25 e 32](https://eur-lex.europa.eu/legal-content/IT/TXT/?uri=CELEX%3A32016R0679)

## Contestazioni economiche

Seguire [contestazioni e sala trattative](CONTESTAZIONI.md) per distinguere una segnalazione da una sospensione documentata e dal consenso ad una nuova ripartizione. Riconciliare la quota controversa per oggetto, territorio, periodo e valuta e conservare la parte certa separata.
