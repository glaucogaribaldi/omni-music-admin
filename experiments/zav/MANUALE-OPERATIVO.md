# Manuale Operativo Workstation e Decoder ZAV (Fase 8)

Questo manuale operativo documenta l'architettura del client gratuito multipiattaforma (**macOS**, **Windows**, **Linux**) e l'integrazione con la workstation OMA per la distribuzione delle release ZAV, come stabilito in `WORKFLOW-ZAV.md` (Fase 8) e `DECODER-E-TERRITORI.md`.

---

## 1. Architettura Multipiattaforma del Decoder Client

Il client è progettato per operare in modo identico e deterministico su tutti e tre i principali sistemi operativi:
- **macOS:** integrato con menu di sistema e supporto per filesystem HFS+/APFS sia read-write che dischi immagine read-only.
- **Linux:** supporto nativo per ambienti X11/Wayland e permessi POSIX standard.
- **Windows:** compatibilità NTFS/ReFS e gestione corretta dei percorsi UNC.

### Componente Core (`experiments/zav/decoder_workstation.py`)
- `ZavRevisionResolver`: client di sincronizzazione con il resolver OMA `/api/zav/check_status`.
- `ZavDecoderClient`: controller applicativo con gestione degli stati di apertura, visualizzatore pubblico, decifratura privata, gestione copertine e audio deck.

---

## 2. Modalità di Apertura e Sicurezza Offline/Online

| Modalità | Stato Utente | Comportamento del Decoder | Visibilità Dati |
|---|---|---|---|
| **Offline** | Anonimo o Autenticato | Nessuna chiamata di rete; mostra esclusivamente la scheda pubblica canonica con la dicitura esplicita `Offline · revision N`. Nessuna attestazione di validità corrente. | Solo metadati pubblici, copertina incorporata, tracklist pubblica. Zero contratti, zero chiavi decifrate in cache. |
| **Online** | Anonimo | Contatta immediatamente il resolver OMA a ogni apertura (anche se la revisione coincide). Verifica firma e stato di revoca. | Scheda pubblica verificata (`Verified · revision N`). |
| **Online** | Titolare Autenticato | Verifica firma e contatta OMA; autentica la sessione dell'utente e sblocca la vista privata autorizzata (contratti, split e deck audio abilitato). | Vista pubblica + Vista privata autorizzata per quota/territorio. |
| **Revocata** | Qualsiasi | OMA segnala la revisione come revocata. Il decoder disabilita immediatamente la verifica della firma e mostra l'avviso `Revoked · revision N`. | Scheda pubblica marcata come non valida; accesso privato inibito. |

---

## 3. Disconnessione Improvvisa e Protezione dei Dati

**Regola di Sicurezza:** alla perdita del segnale di rete o in caso di errore di connessione a documento aperto:
1. La vista privata viene **immediatamente chiusa**;
2. I flussi audio protetti in riproduzione vengono **interrotti all'istante**;
3. Tutte le chiavi di decifratura simmetriche (AES-GCM) e i dati decifrati in memoria volatile vengono **immediatamente distrutti/cancellati** (`cache.clear()`);
4. Lo stato passa a `Offline · revision N`.

---

## 4. Aggiornamenti Differenziali Atomici e Supporti in Sola Lettura

- **Aggiornamento Atomico:** il download di una nuova revisione (es. salto da revisione 3 a 5) viene scritto su un file temporaneo `.tmp_download` e sostituito atomicamente con `os.replace`. Se il download viene interrotto, il file sorgente conserva la revisione valida precedente senza corruzioni.
- **Supporti Read-Only:** se il file originale risiede su un supporto non scrivibile (es. CD-ROM, share read-only o permessi 0444), il decoder crea e aggiorna una copia gestita nella cartella interna dell'applicazione (`managed_copies/<pkg>_rev<N>.zav`), lasciando inalterato il file sorgente.

---

## 5. Risoluzione Copertine Multi-Livello

1. **Manuale Persistente:** un caricamento manuale dell'utente prevale su tutte le fonti e viene memorizzato nella cache locale.
2. **Etichetta / Release:** copertina ufficiale ad alta risoluzione caricata dalla casa discografica nel pacchetto.
3. **Fallback Spotify Conforme:** fallback visivo conforme ricavato via API Spotify in caso di assenza dell'artwork etichetta.
4. **Outage API:** in caso di temporanea indisponibilità del resolver o delle CDN esterne, la copertina manuale o cached persiste a schermo senza mostrare errori.

---

## 6. Misure di Performance Operative

- **Apertura Scheda Pubblica:** `< 1 ms` (misurato: `0.16 ms`).
- **Salto Revisione & Applicazione Delta:** `< 5 ms`.
- **Impronta Memoria Volatile:** `< 25 MB` per il core di decodifica.
