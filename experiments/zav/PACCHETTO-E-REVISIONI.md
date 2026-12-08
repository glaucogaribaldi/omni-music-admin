# Specifica del Formato e delle Revisioni ZAV (Fase 4)

Questo documento definisce il contenitore, il ciclo di vita crittografico, i modelli di pacchetto e i vincoli audio per il formato ZAV in OMA, come prescritto da `MAPPA-ZAV.md`, `SPEC.md`, `DECODER-E-TERRITORI.md` e dal workflow di Fase 4.

---

## 1. Contenitore e Struttura di Archivio

Il pacchetto ZAV è un container **ZIP64** ad accesso casuale con compressione deterministica (`ZIP_STORED` per i master binari per preservare la riproducibilità esatta e la latenza di lettura, `ZIP_DEFLATED` consentito per payload JSON).

### Layout del Contenitore
```text
archive.zav / archive.zavlight / archive.zavdelta
├── manifest.json              # Manifesto pubblico canonicale (JSON UTF-8)
├── signature.sig              # Firma crittografica Ed25519 (64 byte raw)
├── header.json                 # Metadati di firma (key_id, algoritmo, digest SHA-256, revisione)
├── private/
│   ├── payload.bin            # Payload privato cifrato in AES-256-GCM
│   └── nonce.bin              # Nonce univoco a 12 byte per AES-GCM
└── masters/                   # Sezione master audio (solo pacchetto completo)
    ├── <isrc_or_hash>.wav     # File audio originale verificato (WAV PCM 16/24/32-bit, Float 32-bit o FLAC)
    └── asset_references.json  # Riferimenti hash per pacchetti leggeri (nessun byte audio incorporato)
```

---

## 2. Profili di Pacchetto e Misure

| Profilo | Estensione | Contenuto e Scopo | Presenza Master Audio | Dimensione Osservata |
|---|---|---|:---:|:---:|
| **Completo** | `.zav` | Distribuzione ufficiale contenente metadati pubblici, allegati cifrati e master audio originali intatti. | **Sì** (WAV / FLAC) | ~116 KB – centinaia di MB |
| **Leggero** | `.zavlight` | Distribuzione snella con manifesto firmato e riferimenti crittografici SHA-256 agli asset immutabili. | **No** (solo hash) | ~1.8 KB |
| **Delta Mandati** | `.zavdelta` | Aggiornamento rapido di soli accordi, licenze e mandati territoriali. | **No (0 byte master)** | ~1.2 KB |

**Regola Fondamentale del Delta:** Nel pacchetto `.zavdelta` transitano rigorosamente **zero byte di file audio**. Qualsiasi tentativo di inserire master in un delta viene rifiutato a livello architetturale con eccezione `ValueError`.

---

## 3. Gestione Crittografica & Politica di Revoca Chiavi

1. **Autorità di Emissione (`ZavKeyService`):** OMA è l'unico emittente autorizzato. Le revisioni ufficiali sono firmate con chiave privata asimmetrica **Ed25519**.
2. **Cifratura dei Dati Riservati:** Accordi privati, contratti, split e mandati sono cifrati con **AES-256-GCM** utilizzando un nonce casuale a 96 bit (12 byte) generato crittograficamente per ogni emissione.
3. **Politica di Revoca Chiavi:**
   - Quando una chiave di firma viene revocata (`revoke_key(key_id, reason)`), il suo stato viene persistito nel registro di sicurezza.
   - Qualsiasi verifica di vecchie o nuove revisioni firmate con la chiave revocata **fallisce immediatamente** (`is_valid = False`, diagnostica `REVOKED`), impedendo a client o decoder di considerare integro o autentico un pacchetto compromesso.

---

## 4. Specifiche Compatibilità Audio (Round-Trip Byte-Perfect)

OMA conserva gli originali ad alta fedeltà con conservazione del byte esatto (SHA-256 identico pre e post packaging):
- **Frequenza di Campionamento:** 44.100 Hz standard broadcast/CD.
- **WAV PCM:** 16-bit, 24-bit, 32-bit interi (supporto `fmt` chunk canonico a 16 byte o esteso).
- **WAV IEEE Float:** 32-bit floating point (`wFormatTag = 3`).
- **FLAC:** contenitore nativo `fLaC` con blocco `STREAMINFO` a 44,1 kHz.

---

## 5. Concorrenza e Transazionalità

- L'emissione di una nuova revisione è vincolata a un controllo di concorrenza ottimistica sulla tabella `package_snapshots(package_id, revision)`.
- Due processi concorrenti non possono emettere la stessa revisione: una delle transazioni fallisce con eccezione `RuntimeError` (`Conflict: package already emitted`), prevenendo scritture parziali o corruzioni dello stato.
