# Fase 7 · Ledger e attestazioni NFT di prova

Questo incarico estende esclusivamente la [fase 7](WORKFLOW-ZAV.md). Riprendere dal [checkpoint 06](checkpoints/FASE-06.md). BT07 e BT07-NFT sono due risultati distinti dello stesso checkpoint. Le fasi 8 e 9 restano subordinate a nuove autorizzazioni. Nessun contatto con il partner pilota in questa fase.

## 7A · Prima rendere contabilizzabile l’esito della sala trattative

Alla base `9c5aff5`, `ZavDisputeManager` conserva le istruzioni `LEDGER_ADJUSTMENT_POSTING` in una lista in memoria e assegna alla singola istruzione un ID casuale. Collegare l'approvazione definitiva a una registrazione durevole prima di rispondere con successo. Conservare perimetro, versione/digest approvati, organizzazione, parti, diritto, territorio e competenza insieme alla proposta risultante. Usare una chiave univoca di origine (organizzazione, caso, versione, tipo evento) e una chiave di contabilizzazione per riga interessata; distinguere istruzione, consumo e rettifica già registrata. La certificazione NFT non è una condizione per contabilizzare. Una rettifica puramente contabile non emette un token.

Completare tutto BT07 nel workflow. Aggiungere una prova con processo/connessione nuovi dopo accettazione e prima della contabilizzazione, e una dopo commit contabile ma prima della conferma di consumo. Da 100 EUR con 10 EUR in sospeso devono risultare, per una rettifica retroattiva 6/4, esattamente 90 EUR certi, 6 e 4 attribuiti, sospeso zero anche al secondo replay. Con decorrenza futura i 10 EUR storici restano in sospeso. Un guasto della rete blockchain non interrompe né duplica il ledger.

## 7B · Un NFT per versione confermata di un mandato o di una cessione

1. **Caso minimo.** Usare un mandato sintetico di sub-publishing francese, due parti verificate di test, un wallet organizzativo di prova e una decorrenza/scadenza esplicita. Solo dopo tutte le conferme sulla stessa versione e le eventuali firme previste, OMA prepara l’attestazione. Il wallet accetta l’associazione con il destinatario. Nessun mint per proposta pendente, semplice contestazione, modifica del file audio o nuovo rendiconto.
2. **Contratto di test.** Su rete EVM implementare [ERC-721](https://eips.ethereum.org/EIPS/eip-721) con blocco permanente dei trasferimenti secondo [ERC-5192](https://eips.ethereum.org/EIPS/eip-5192), usando librerie mantenute e dipendenze fissate. Limitare l’emissione all’identità tecnica OMA di test, distinta dalle chiavi di firma ZAV e dalle credenziali reali. Convalidare interfacce ERC-165, proprietario del token e blocco. La scadenza del mandato è indipendente dall’esistenza del token.
3. **Prova con dati minimi.** Versionare la serializzazione canonica della prova. Vincolare l’impronta ai termini, all’impronta del documento e alla versione esatta mediante un sale casuale privato per versione. Sulla rete solo identificativi opachi e commitment, oltre agli indirizzi/eventi necessari. Nel .zav usare riferimenti firmati a chain ID, contratto e token ID nella sezione autorizzata; evitare correlazioni pubbliche tra release e accordo riservato. Conservare sale, documento e termini nella parte privata. Niente nomi, IPI, ISRC, quote, importi, file, URI privati o wallet di produzione nei dati pubblicati.
4. **Scrittura affidabile.** Salvare la richiesta in una coda persistente legata all’accordo confermato. Usare un identificativo di emissione stabile per versione con unicità anche nel contratto. Distinguere richiesta, invio, transazione osservata e conferma secondo la rete. In caso di timeout o riavvio riconciliare prima di ritentare, gestendo ricevuta persa o transazione non più canonica. Sostituzione/proroga con nuove conferme genera un’attestazione successiva e conserva il riferimento alla precedente. La firma della revisione ZAV continua a richiedere i controlli ERN e CWR. Un wallet con il token continua a dover soddisfare login, diritti e autorizzazioni OMA per qualsiasi dato privato.
5. **Verifica indipendente.** Fornire un comando in sola lettura che, partendo da rete, indirizzo contratto OMA atteso, token ID, termini sintetici e sale di test, verifichi su RPC proprietario, stato di blocco e commitment, senza invocare API OMA. Documentare ciò che la prova attesta e tenere separati possesso del token, efficacia contrattuale, autorizzazioni audio e contabilità.

## BT07-NFT · Cosa dimostrare

| Scenario | Risultato atteso |
|---|---|
| Due conferme valide, stesso accordo inviato due volte e worker riavviato | Una sola attestazione e una sola fatturazione applicabile al proponente. Nessuna riga di royalty generata dal mint. |
| Manca una conferma, il documento è cambiato o l’emittente è estraneo | Emissione impedita; per termini aggiornati servono le nuove conferme. |
| Wallet ricevente prova a trasferire, oppure richiede contratti/master con il solo token | Trasferimento respinto. Nessun accesso privato attribuito dal possesso del token. |
| Documento o sale errato; riferimento a un altro contratto | Verifica indipendente fallita. |
| Mandato scaduto, sostituito oppure soltanto contestato | Lo storico resta verificabile; la nuova versione richiede accordo. La sola contestazione non modifica token o diritti. |
| RPC indisponibile o risposta persa dopo il mint | Ledger riconciliato, richiesta persistente, successiva riconciliazione senza doppio mint. |

Eseguire prima su EVM locale con smart contract effettivamente deployato. Per dimostrare una verifica da terzi, effettuare anche un mint su testnet pubblica EVM con soli dati sintetici e token di test, se autorizzato nel messaggio di avvio e se RPC e fondi test sono disponibili. Riportare separatamente simulazione, EVM locale e testnet pubblica. Riportare per quest’ultima chain ID, indirizzo contratto, token ID, hash/blocco della transazione e comando di verifica; mai chiavi private. Se manca un prerequisito, completare ledger e prove locali, registrare il blocco e fermarsi. Vietati mainnet, acquisti di fondi, cataloghi reali e deploy OMA di produzione.

## Consegna

Pubblicare codice e collaudi sul branch d’incubazione, rieseguire regressioni applicabili e demo. In `experiments/zav/checkpoints/FASE-07.md` distinguere BT07, BT07-NFT locale e prova pubblica, con risultati attesi/osservati, comandi, evidenze, eventuali limiti e commit. Fermarsi e attendere Giacomo. Un mock non soddisfa la prova on-chain.
