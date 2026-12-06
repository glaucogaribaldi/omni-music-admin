-- Source fractions survive solely in the original import snapshot.
ALTER TABLE work_shares RENAME TO legacy_work_share_import;
CREATE TABLE cwr_interests (
    id INTEGER PRIMARY KEY,
    cliente_id TEXT NOT NULL,
    opera_id TEXT NOT NULL,
    soggetto_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK(length(role) BETWEEN 1 AND 3),
    basis TEXT NOT NULL CHECK(basis IN ('ownership','collection')),
    territory TEXT NOT NULL DEFAULT '',
    pr INTEGER CHECK(pr IS NULL OR (typeof(pr)='integer' AND pr BETWEEN 0 AND 10000)),
    mr INTEGER CHECK(mr IS NULL OR (typeof(mr)='integer' AND mr BETWEEN 0 AND 10000)),
    sr INTEGER CHECK(sr IS NULL OR (typeof(sr)='integer' AND sr BETWEEN 0 AND 10000)),
    CHECK((basis='ownership' AND territory='') OR (basis='collection' AND territory<>'')),
    FOREIGN KEY(cliente_id,opera_id) REFERENCES works(cliente_id,opera_id),
    FOREIGN KEY(cliente_id,soggetto_id) REFERENCES subjects(cliente_id,soggetto_id),
    UNIQUE(opera_id,soggetto_id,role,basis,territory)
);
INSERT INTO cwr_interests(cliente_id,opera_id,soggetto_id,role,basis,pr,mr)
SELECT cliente_id,opera_id,soggetto_id,
       CASE ruolo WHEN 'Compositore' THEN 'C' WHEN 'Autore del testo' THEN 'A' ELSE NULL END,
       'ownership', CAST(cwr_dem_5char AS INTEGER),CAST(cwr_drm_5char AS INTEGER)
FROM legacy_work_share_import;
CREATE VIEW cwr_master_register AS
SELECT w.cliente_id AS client_id,w.opera_id AS work_id,w.titolo AS title,w.iswc_test AS iswc,w.version,
       i.soggetto_id AS party_id,s.nome_fittizio AS party_name,s.ipi_code AS ipi,i.role,i.basis,i.territory,i.pr,i.mr,i.sr
FROM works w LEFT JOIN cwr_interests i ON w.opera_id=i.opera_id
LEFT JOIN subjects s ON i.soggetto_id=s.soggetto_id;
CREATE TABLE cwr_replica_queue (
    scope TEXT NOT NULL CHECK(scope IN ('master','client')), client_id TEXT NOT NULL,
    work_id TEXT NOT NULL, version INTEGER NOT NULL, applied_version INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(scope,client_id,work_id), FOREIGN KEY(client_id,work_id) REFERENCES works(cliente_id,opera_id)
);
INSERT INTO cwr_replica_queue(scope,client_id,work_id,version)
SELECT scopes.scope,w.cliente_id,w.opera_id,w.version FROM works w
CROSS JOIN (SELECT 'master' AS scope UNION ALL SELECT 'client') scopes;
CREATE TRIGGER cwr_new_work AFTER INSERT ON works BEGIN
    INSERT INTO cwr_replica_queue(scope,client_id,work_id,version) VALUES
    ('master',NEW.cliente_id,NEW.opera_id,NEW.version),('client',NEW.cliente_id,NEW.opera_id,NEW.version);
END;
CREATE TRIGGER cwr_work_revision AFTER UPDATE OF version ON works BEGIN
    UPDATE cwr_replica_queue SET version=NEW.version WHERE work_id=NEW.opera_id;
END;
CREATE TABLE cwr_sheet_rows (
    sheet_id TEXT NOT NULL, work_id TEXT NOT NULL REFERENCES works(opera_id),
    slot INTEGER NOT NULL, row_no INTEGER NOT NULL CHECK(row_no>=2), previous_json TEXT,
    PRIMARY KEY(sheet_id,work_id,slot), UNIQUE(sheet_id,row_no)
);
CREATE TRIGGER cwr_recording_link AFTER INSERT ON recording_works BEGIN
    UPDATE works SET version=version+1 WHERE opera_id=NEW.opera_id;
END;
CREATE TRIGGER cwr_recording_unlink AFTER DELETE ON recording_works BEGIN
    UPDATE works SET version=version+1 WHERE opera_id=OLD.opera_id;
END;
CREATE INDEX cwr_linked_recordings ON recording_works(opera_id,registrazione_id);
CREATE INDEX cwr_local_codes ON work_codes(opera_id);
