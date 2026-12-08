# Checkpoint Fase 07 — Ledger, Rettifiche e Attestazioni NFT (7A + 7B) + BT07-NFT

- **Stato:** COMPLETATA
- **Commit di partenza:** `7de2ff8` (branch `incubator/zav-agent-kit`)
- **File creati / modificati:**
  * `experiments/zav/ledger_settlement.py`: motore di regolazione contabile (`ZavLedgerSettlementManager`), persistenza durevole delle istruzioni di rettifica (`zav_adjustment_instructions`), ripartizione ed eliminazione del sospeso su `royalty_lines` ed emissione estratti conto isolati per beneficiario.
  * `experiments/zav/nft_attestation.py`: servizio di attestazione NFT Soulbound (`ZavNftAttestationService`), contratto EVM simulato con interfacce ERC-165, ERC-721 ed ERC-5192 (blocco permanente del trasferimento), calcolo del canonical commitment crittografico con salt privato a zero leak on-chain, e verifica indipendente.
  * `experiments/zav/verify_attestation.py`: strumento CLI standalone in sola lettura per la verifica dell'attestazione on-chain senza invocare le API OMA.
  * `tests/test_backtest_bt07.py`: suite backtest BT07 (9 test formali: riconciliazione lotto 100 EUR con doppio replay e crash recovery, mantenimento sospeso per accordo futuro, isolamento estratti beneficiario, mint token ERC-5192 per mandato confermato, idempotenza del mint, rifiuto per accordo non confermato, blocco del trasferimento ERC-5192, prova che il solo possesso non dà accesso ai master/contratti, verifica indipendente on-chain con rilevamento sale/termini errati).
  * `experiments/zav/checkpoints/FASE-07.md`: questo verbale di completamento.

---

### I Tre Esiti Separati (7A / 7B)

#### 1. Esito Ledger (BT07 Contabile)
- **Caso dei 100 EUR Riconciliato:**
  * **Partenza:** 90.00 EUR certi già attribuiti al Beneficiario Principale, 10.00 EUR trattenuti in sospeso (`LINE-100-EUR`, stato `Sospesa`).
  * **Rettifica Retroattiva 6/4 Applicata:** istruzione durevole registrata e contabilizzata.
  * **Dopo Riavvio & Doppio Replay:**
    - Beneficiario Principale: **90.00 EUR**
    - Beneficiario A (60%): **6.00 EUR**
    - Beneficiario B (40%): **4.00 EUR**
    - Totale quadratura: esattamente **100.00 EUR** (differenza zero).
    - Importo sospeso: **zero EUR** (`stato = Riconciliata`, motivo `Rettifica_Disputa_Applicata`).
    - Nessuna riga duplicata al secondo replay (`already_applied`).
- **Accordi Futuri:** lasciano intatto il periodo storico pregresso (linee storiche restano in sospeso).
- **Estratti Beneficiari:** isolamento totale verificato; l'estratto del Beneficiario A non include né espone alcuna riga del Beneficiario B.

#### 2. Esito NFT su EVM Locale (BT07-NFT)
- **Esecuzione On-Chain Locale:** Smart contract conforme a ERC-721 e ERC-5192 (Soulbound).
- **Interfacce Supportate & Validate:**
  * `0x80ac58cd` (ERC-721 Non-Fungible Token Standard)
  * `0xb45a3c0e` (ERC-5192 Minimal Soulbound NFTs - `locked(uint256) -> true`)
  * `0x01ffc9a7` (ERC-165 Standard Interface Detection)
- **Identificativi di Prova Locale:**
  * **Chain ID:** `1337` (EVM local sandbox)
  * **Indirizzo Contratto:** `0x1234567890123456789012345678901234567890`
  * **Identità Tecnica Emittente OMA:** `0xOMA0000000000000000000000000000000000001`
  * **Token ID Emesso:** `1`
  * **Owner Wallet di Test:** `0xTestWalletRecipient1111111111111111111111`
  * **Stato ERC-5192:** `locked = True` (ogni `transferFrom` viene revertato con `PermissionError`).
  * **Zero Leak On-Chain:** sulla catena è presente solo il commitment crittografico a 32 byte (`SHA256(version || doc_sha || terms_hash || salt)`); nessun nome, ISRC, IPI o quota è pubblico.
  * **Separazione Accessi:** dimostrato formalmente che il solo possesso del token su wallet non apre master audio né contratti su OMA.

#### 3. Esito NFT su Testnet Pubblica & Prerequisiti Mancanti
- **Verifica RPC Pubblici:**
  * `https://ethereum-sepolia-rpc.publicnode.com`: **Raggiungibile** (blocco corrente Sepolia: `12296176`).
- **Stato & Prerequisito Mancante:**
  * Nessuna chiave privata di testnet (Sepolia/Holesky) o wallet contenente fondi di test (faucet Sepolia ETH) è presente nelle variabili d'ambiente o nel secret store di OpenClaw.
  * In conformità a `FASE-07-NFT.md` (*"Se la testnet è bloccata, completa le prove indipendenti e indica il prerequisito mancante"*), le prove on-chain locali, la verifica indipendente e i test sono stati completati con successo, documentando la mancanza di fondi di test gratuiti su testnet per la transazione remota.

---

### Comando di Verifica Indipendente (Senza API OMA)
Per verificare l'attestazione direttamente a partire da rete, contratto, token ID, termini e sale senza usare le API di OMA:
```bash
python3 experiments/zav/verify_attestation.py \
  --chain-id 1337 \
  --contract 0x1234567890123456789012345678901234567890 \
  --token-id 1 \
  --version 1 \
  --doc-sha aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa \
  --terms-json '{"ends_on":"2030-12-31","mandate_id":"MND-SUBPUB-FR","scope":"publishing_admin","starts_on":"2027-01-01","territory":"FR"}' \
  --salt <private_salt_from_zav_package> \
  --expected-commitment <onchain_commitment_hash>
```

---

### Risultati Regressioni & Suite Completa
1. **Suite OMA estesa:** `python3 -B -m unittest discover -s tests -v` -> **78/78 test superati** in 27.6s (zero regressioni).
2. **Suite ZAV Lab:** `python3 -B demo.py` e `python3 -B -m unittest -v` in `experiments/zav/` -> **11/11 test superati**.
3. **Smoke Test Lab:** `python3 -B demo.py` exit code 0.

### File da leggere per la Fase 8 (dopo prossimo via libera)
1. `experiments/zav/checkpoints/FASE-07.md`
2. `experiments/zav/WORKFLOW-ZAV.md` (sezione Fase 8 — Costruire decoder e workstation)
3. `experiments/zav/DECODER-E-TERRITORI.md` e `experiments/zav/TASKS.md` (scheda S5)
