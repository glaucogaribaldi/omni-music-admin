# Checkpoint Fase 01 — Fissare baseline, ambiente e prove

- **Stato:** COMPLETATA
- **Commit di partenza:** `000b754` (branch `incubator/zav-agent-kit`)
- **File creati / modificati:**
  * `experiments/zav/inventory_fase01.json` (inventario eseguibile runtime, librerie, stato componenti e mappatura dati)
  * `experiments/zav/checkpoints/FASE-01.md` (questo verbale sintetico di baseline)

### Esecuzione Backtest BT01 & Risultati
1. **Suite OMA Radice:** `python3 -B -m unittest discover -s tests -v`
   - **Osservato:** 33/33 test superati in 11.61s (sicurezza, CWR v2.2, DDEX ERN 4.3.2, contratti, streaming parziale RFC 7233). Nessun errore.
2. **Demo ZAV:** `python3 -B demo.py` (in `experiments/zav/`)
   - **Osservato:** Exit code 0, generata bozza `DEMO-ZAV-1` (824 byte), verificate proiezioni temporali mandati (2027 attivo, 2028 master inattivo in FR).
3. **Suite ZAV Lab:** `python3 -B -m unittest -v` (in `experiments/zav/`)
   - **Osservato:** 11/11 test superati in 0.002s (mandati territoriali, conflitti eventi, quote, validazione entita).
4. **Ricreazione DB da Seed:** `python3 -B backend/init_db.py --output /tmp/test.db`
   - **Osservato:** Exit code 0, ricreate 50 tabelle relazionali, 9.000 opere, 12.000 registrazioni, 1.320 release, verificata quadratura royalty 145.00€ / 55.00€.

### Stato Componenti & Pilota Esterno Dischi Sotterranei
- **Stato Componenti:** Catalog, CWR, DDEX ERN, Auth (PBKDF2) e FTPS operano con dati/schemi reali. OpenSign e Stitch restano configurati come integrazioni sandbox esterne. I moduli ZAV operano in modalita simulata/sintetica (.zavdraft).
- **Pilota Dischi Sotterranei (C-00007 / CAT-00007):** In stato *"pilota da eseguire"*. Dati reali riservati mantenuti fuori dal repository; campionatura (~10 tracce) concordata in privato sulla base del questionario gia acquisito.
- **Decisioni o blocchi richiesti:** Nessun blocco tecnico rilevato.

### File da leggere nella sessione successiva (Fase 2)
1. `experiments/zav/checkpoints/FASE-01.md`
2. `experiments/zav/WORKFLOW-ZAV.md` (sezione Fase 2)
3. `experiments/zav/MAPPA-ZAV.md` e `experiments/zav/SPEC.md`
