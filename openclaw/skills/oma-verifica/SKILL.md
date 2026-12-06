---
name: oma-verifica
description: Verifica una milestone di Omni Music Admin su staging tramite record, prove ripetibili ed evidenze operative. Usare prima di dichiarare completato un modulo OMA.
---

# Revisione OMA

Lavora nella copia di staging della revisione assegnata. Annota commit, ambiente, versione SQLite e dati di prova. Tieni distinti un riscontro sul sito, un test locale e un log Brody. Conserva gli identificativi delle prove, oscurando segreti e dati personali.

1. Esegui `python3 -m unittest discover -s tests -v` dalla radice. Per la migrazione usa `python3 backend/migrate_catalog.py data/oma.db <nuovo-file.sqlite>`. Registra conteggi, esito di foreign_key_check e quadratura per valuta. Confronta gli ID e i record di origine.
2. Catalogatore: verifica opera senza ISWC, cover e medley. Verifica CWR sulla lunghezza dei record e sul profilo del destinatario. Usa un ACK di test con esito diverso per due opere.
3. Distribuzione: collega il test a un file reale di staging. Registra hash locale e remoto, tentativo fallito, ripresa e verifica prima della pulizia. ERN richiede un payload e un riscontro di prova.
4. Royalties: importa due volte lo stesso file, poi prova una riga ignota, uno storno e un'eccezione. Riconcilia fonte, riga, beneficiario, valuta e base. Un periodo chiuso conserva le attribuzioni originali.
5. Contratti e live: richiedi una busta di test con due firmatari e ricevuta finale. Verifica che il cambio data riapra la pratica. Per ogni rapporto NR verifica il mandato e il riscontro associato.
6. Operazioni: verifica autenticazione e autorizzazioni lato server con due identità di staging. Per i fogli prova entrambe le direzioni, una modifica concorrente e la replica integrale nel MASTER. Per lo stato H24 allega ultimo heartbeat, esito e data.
7. Classifica ogni risultato come verificato, simulato, mancante o non osservabile. Correda ogni risultato con file, comando o evidenza. Invia a Giacomo il riepilogo delle differenze e il link alla PR.

I controlli e i calcoli girano senza LLM. Usa il modello per revisione e interpretazione. Non inviare materiali a partner o enti. L'approvazione di Giacomo si applica al destinatario e alla versione esatta. Chiusure e deploy su dati reali rimangono separati dalle prove.

## CWR publishing and English workstation

1. Rebuild a new staging copy with schema version 3. Open it using `OMA_DB_PATH=<copy> OMA_STAGING_CLIENT=C-00001 python3 backend/server.py` at http://127.0.0.1:8420/. The local editor is for synthetic records. Production requires authenticated sessions, validated client memberships, and a separate global admin policy.
2. Save an original work and an interest of 16.67% PR. Check 1667 in cwr_interests, blank SR, and both revision requests in cwr_replica_queue. Link a cover to the existing work ID. Keep SIAE verticals in the import adapter. On an ambiguous role or share classification, stop for review.
3. Configure one private spreadsheet per client and the integral master in sheet_replicas. Prepare independent Sheets credentials on Brody (Python google-auth and requests). Run `python3 backend/cwr_sync.py <copy> --limit 10` with a single scheduler on staging. This writes only the dedicated OMA CWR Register tab. Keep this projection under worker control: use separate edit tabs for admin proposals, with base revision, conflict handling and audit before applying to the DB. Handle manual reordering, replica replacement and initial backfill by reconciling row mappings first. Respect Google quotas. Capture readback for both target revisions and monitor queue age. Bidirectional admin intake and production scheduling require separate acceptance.
4. Generate the recipient-specific .V22 only when preparing a registration, validate the fixed-width records against the receiving society profile and bind admin approval to the file hash before dispatch. Store NWR/REV history and ACK per work. Source provenance does not imply territory collection rights or SR.
5. The operator UI is English only, including validation, empty states and approvals. Preserve repertoire metadata. Use the Orchard catalog interactions observed on the authorized session: product/project views, context filters, column visibility and delivery drill-down. Use original OMA styling and synthetic fixtures for screenshots.

## Distribution, image previews and media intake

Migrate an existing database to a new schema-3 copy. Dependencies for this module are Pillow, ffprobe and lxml. Keep publishing and its CWR replicas on their existing workflow. In staging, configure OMA_STAGING_CLIENT and OMA_DB_PATH and open the loopback editor.

1. In New release choose Album, EP or Single. Search the client's recordings by title, ID or ISRC. Add and reorder tracks within discs. Verify that a single and an album can reference the same recording and that their product artwork is independent of the recording artwork.
2. Upload an actual JPEG to each selected entity. Verify the thumbnail in both catalog lists, plus the full cover view in each detail. Upload an audio original with any extension. Inspect codec, channels and sample rate. Unrecognised sources go to format review. Preserve original bytes and SHA-256. A DSP-specific encoding or a permitted derivative must be assessed separately.
3. On Brody provision OMA_MEDIA_SPOOL, an absolute OMA_FTP_ROOT and OMA_FTP_HOST, OMA_FTP_USER, OMA_FTP_PASSWORD plus optional port via the service's secret environment. Run backend/media_archive.py with the database path every two hours. Test explicit FTPS on the actual archive host. Verify bytes through a remote reread before local cleanup. Archive paths and database timestamps must agree after a failed transfer and a retry. Back up the DB and thumbnail data.
4. Obtain ERN 4.3.2 and its AVS dependency from the official DDEX distribution. Pin both to the agreed version on Brody, point the XSD import to the local AVS copy, and set OMA_ERN_XSD to the local release-notification.xsd. Use the same variable with the test suite. Verify the implementation licence and partner profile before production onboarding.
5. The staging exporter produces a TestMessage, a typed main release, one TrackRelease per distinct recording, resource references, disc/track order, release and optional track artwork, and a territory-specific subscription streaming test deal. Supply explicit sender and recipient test DPIDs. The staging audio profile accepts FLAC and 16/24-bit little-endian PCM WAV. The ZIP is an internal exchange artifact. Partner codec rules, transport, onboarding, acknowledgements and release updates/takedowns require destination-specific integration. Save admin approval against exact bytes and destination before enabling external delivery.
6. Verify two discs, reused ISRC, separate artwork, rejected non-JPEG, unknown audio preserved, partial upload, and remote checksum mismatch. Keep preview thumbnails and audio originals private, and configure authenticated media routes and proxy upload limits before exposing the client portal.

References: https://ern.ddex.net/ · https://kb.ddex.net/reference-material/standards-specifications/ · https://kb.ddex.net/implementing-each-standard/electronic-release-notification-message-suite-%28ern%29/
