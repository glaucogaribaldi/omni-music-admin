CREATE TABLE asset_details (
    file_id TEXT PRIMARY KEY NOT NULL REFERENCES media_files(file_id),
    properties TEXT NOT NULL, thumbnail BLOB
);
CREATE INDEX recording_assets ON recording_files(cliente_id,registrazione_id);
CREATE INDEX release_assets ON release_files(cliente_id,uscita_id);
CREATE TABLE release_distribution (
    cliente_id TEXT NOT NULL, uscita_id TEXT PRIMARY KEY NOT NULL,
    artist TEXT NOT NULL, genre TEXT NOT NULL,
    FOREIGN KEY(cliente_id,uscita_id) REFERENCES releases(cliente_id,uscita_id)
);
