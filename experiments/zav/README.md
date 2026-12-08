# ZAV · laboratorio OMA

Un editore italiano manda un brano a un partner francese. Il brano è già uscito su singolo e album. Il partner riceve sia un mandato editoriale sia una licenza master. Il 1° gennaio 2028 la licenza master è scaduta, mentre il mandato editoriale dura ancora un anno. Questa è la prima storia che il codice deve saper ricostruire.

## Piano definitivo di integrazione

Aprire la [mappa tecnica](MAPPA-ZAV.md) per entità, API e dipendenze; seguire il [workflow in nove fasi](WORKFLOW-ZAV.md) per costruzione e backtest. Il [copione di collaudo e consegna](COLLAUDO-E-CONSEGNA.md) comprende simulazione UX, report finale e passaggio conclusivo a OMA Master.

## Avvio in un minuto

Dalla radice del repository, con Python 3.9 o successivo, senza installare pacchetti:

```sh
cd experiments/zav
python3 -B demo.py
python3 -B -m unittest -v
```

Per conservare la bozza, esegui `python3 -B demo.py --out esempio.zavdraft` scegliendo un nome libero. La demo legge la bozza dal disco e visualizza UPC e posizione della stessa registrazione sulle due release. In seguito legge gli eventi privati da una fixture separata e calcola i due diritti alle date di confine. Il pacchetto contiene solo il manifesto pubblico.

## Entrare nel progetto

| Se vuoi… | Apri |
|---|---|
| Dare il primo incarico a OpenClaw | [Avvio dell’agente](OPENCLAW.md) |
| Capire cosa succede online, offline e per territorio | [Decoder e accordi territoriali](DECODER-E-TERRITORI.md) |
| Aprire una contestazione e proporre un nuovo split | [contestazioni e sala trattative](CONTESTAZIONI.md) |
| Seguire verifica dei titolari, contratti e flussi economici | [Schemi di identità e rendicontazione](IDENTITA-E-RENDICONTI.md) |
| Conoscere le decisioni di prodotto già prese | [Specifica e permessi](SPEC.md) |
| Vedere ordine del lavoro e prove di accettazione | [Workflow definitivo](WORKFLOW-ZAV.md) |
| Cambiare il catalogo o le date della demo | [Catalogo](examples/public.json) e [mandati](examples/mandates.json) |
| Capire come gira il prototipo | [Archivio](draft.py), [proiezione dei mandati](mandates.py), [test](test_zav.py) |

Il profilo sperimentale `zav-draft/0` produce esclusivamente `.zavdraft`. I test coprono la struttura pubblica, le relazioni e il calcolo locale dei mandati. Firma OMA, controlli DDEX/CWR, cifratura dei master, account, API e decoder grafico sono lavori successivi. Tutti i dati degli esempi sono inventati.
