# OpenClaw · primo incarico

Usa questo testo per avviare il lavoro.

> Apri il repository glaucogaribaldi/omni-music-admin sul branch incubator/zav-agent-kit. Lavora in experiments/zav. Leggi README.md e SPEC.md, esegui la demo e i test, poi prendi la scheda S1 di TASKS.md. Usa come primo caso “Lettere dal porto”, pubblicato come singolo e come traccia 7 dell’album. Consegna gli adattatori e le prove indicate in S1. Usa la versione di OMA disponibile nel checkout e registra il commit esatto rispetto al quale hai eseguito il collaudo.

## Modalità di lavoro

1. Esegui `python3 -B demo.py` e `python3 -B -m unittest -v` dalla cartella del laboratorio. Conserva questa prova come riferimento durante le modifiche.
2. Leggi il codice OMA richiamato dalla scheda e i test dei relativi chiamanti. Usa copie temporanee dei dati sintetici per gli adattatori. Le integrazioni applicative, i flussi di produzione e il deploy restano una fase successiva.
3. Mantieni codice, fixture, test e note della scheda sotto `experiments/zav/`. Verifica il diff rispetto al punto di partenza. Conserva gli output temporanei dei validatori fuori dal repository, salvo campioni sintetici utili e riproducibili.
4. Al termine lascia un breve resoconto con commit di base, comando per ripetere il collaudo, prove riuscite, prove bloccate e prossimo compito. Se un controllo esterno manca, identifica lo strumento e il messaggio interessato. Il prossimo agente deve poter riprendere da qui.
