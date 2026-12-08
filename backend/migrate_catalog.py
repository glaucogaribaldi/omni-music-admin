"""Produce a validated staging database from a consistent SQLite snapshot."""
import argparse
import os
from pathlib import Path
import sqlite3
import tempfile


def publish_new(target, build):
    """Atomically publish a complete file, never replacing an existing target."""
    target = Path(target)
    if target.exists():
        raise FileExistsError(target)
    with tempfile.TemporaryDirectory(prefix=".oma-", dir=target.parent) as tmp:
        path = Path(tmp) / "staging.sqlite"
        build(path)
        os.link(path, target)


PARENTS = {
    "subjects": ["FOREIGN KEY(cliente_id) REFERENCES clients(cliente_id)",
                 "UNIQUE(cliente_id,soggetto_id)"],
    "works": ["FOREIGN KEY(cliente_id) REFERENCES clients(cliente_id)", "UNIQUE(cliente_id,opera_id)"],
    "releases": ["FOREIGN KEY(cliente_id) REFERENCES clients(cliente_id)", "UNIQUE(cliente_id,uscita_id)"],
    "recordings": ["FOREIGN KEY(cliente_id,catalogo_id) REFERENCES catalogs(cliente_id,catalogo_id)",
                   "FOREIGN KEY(cliente_id,artista_id) REFERENCES subjects(cliente_id,soggetto_id)",
                   "UNIQUE(cliente_id,registrazione_id)", "UNIQUE(catalogo_id,isrc_normalized)"],
    "work_codes": ["FOREIGN KEY(opera_id) REFERENCES works(opera_id)", "UNIQUE(opera_id,ente,codice,tipo)"],
    "work_shares": ["CHECK(num_dem>=0 AND den_dem>0 AND num_dem<=den_dem AND drm_percento BETWEEN 0 AND 100)"],
    "recording_works": ["UNIQUE(registrazione_id,opera_id,ordine)", "CHECK(ordine>0)"],
    "tracklist": ["UNIQUE(uscita_id,disco,posizione)", "CHECK(disco>0 AND posizione>0)"],
}
# Anchor each relation to the tenant that owns both end points.
BRIDGES = {
    "work_shares": [("works", "opera_id"), ("subjects", "soggetto_id")],
    "recording_works": [("recordings", "registrazione_id"), ("works", "opera_id")],
    "tracklist": [("releases", "uscita_id"), ("recordings", "registrazione_id")],
}


def migrate(conn):
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version not in (0, 1, 2, 3, 4, 5, 6):
        raise ValueError(f"Versione schema sconosciuta: {version}")
    if version == 0:
        conn.execute("CREATE UNIQUE INDEX oma_catalog_client ON catalogs(cliente_id,catalogo_id)")
        for table, constraints in PARENTS.items():
            schema = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
                                  (table,)).fetchone()[0]
            idx = [r[0] for r in conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL", (table,))]
            fields = [r[1] for r in conn.execute(f'PRAGMA table_info({table})')]
            projection = ["old." + col for col in fields]
            additions = list(constraints)
            if table in BRIDGES:
                additions.insert(0, "cliente_id TEXT NOT NULL")
                fields.append("cliente_id")
                parent, key = BRIDGES[table][0]
                projection.append(f"(SELECT cliente_id FROM {parent} WHERE {key}=old.{key})")
                for parent, key in BRIDGES[table]:
                    additions.append(f"FOREIGN KEY(cliente_id,{key}) REFERENCES {parent}(cliente_id,{key})")
            definition = schema[schema.index("("):schema.rindex(")")]
            conn.execute(f"CREATE TABLE stage_{table} {definition}," + ",".join(additions) + ")")
            conn.execute(f"INSERT INTO stage_{table} ({','.join(fields)}) SELECT {','.join(projection)} FROM {table} AS old")
            conn.execute(f"DROP TABLE {table}")
            conn.execute(f"ALTER TABLE stage_{table} RENAME TO {table}")
            for sql in idx:
                conn.execute(sql)
        conn.execute("""
            CREATE TABLE neighboring_rights (
                rapporto_id TEXT PRIMARY KEY NOT NULL,
                cliente_id TEXT NOT NULL,
                registrazione_id TEXT NOT NULL,
                soggetto_id TEXT NOT NULL,
                vista TEXT NOT NULL CHECK(vista IN ('Produttore','AIE')),
                ruolo TEXT NOT NULL,
                mandato TEXT,
                territorio TEXT NOT NULL,
                dal TEXT NOT NULL,
                al TEXT CHECK(al IS NULL OR al>=dal),
                stato_pratica TEXT NOT NULL DEFAULT 'Bozza',
                ricevuta TEXT,
                FOREIGN KEY(cliente_id, registrazione_id) REFERENCES recordings(cliente_id, registrazione_id),
                FOREIGN KEY(cliente_id, soggetto_id) REFERENCES subjects(cliente_id, soggetto_id)
            )
        """)
        conn.execute("CREATE INDEX oma_nr_recording ON neighboring_rights(registrazione_id)")
        sql = Path(__file__).with_name("operations.sql").read_text(encoding="utf-8")
        statement = ""
        for line in sql.splitlines(keepends=True):
            statement += line
            if sqlite3.complete_statement(statement):
                conn.execute(statement)
                statement = ""
        if statement.strip():
            raise ValueError("Definizione SQL incompleta")
        conn.execute("PRAGMA user_version=1")
    if version < 2:
        invalid = conn.execute("""SELECT id FROM work_shares WHERE
            cwr_dem_5char IS NULL OR cwr_drm_5char IS NULL OR
            cwr_dem_5char NOT GLOB '[0-9][0-9][0-9][0-9][0-9]' OR
            cwr_drm_5char NOT GLOB '[0-9][0-9][0-9][0-9][0-9]' LIMIT 1""").fetchone()
        if invalid:
            raise ValueError(f"Invalid CWR import at share {invalid[0]}")
        statement = ""
        for line in Path(__file__).with_name("cwr.sql").read_text().splitlines(True):
            statement += line
            if sqlite3.complete_statement(statement):
                conn.execute(statement)
                statement = ""
        conn.execute("PRAGMA user_version=2")
    if version < 3:
        for statement in Path(__file__).with_name("distribution.sql").read_text().split(";"):
            if statement.strip():
                conn.execute(statement)
        conn.execute("PRAGMA user_version=3")
    if version < 4:
        zav_sql_path = Path(__file__).with_name("zav_model.sql")
        if zav_sql_path.exists():
            statement = ""
            for line in zav_sql_path.read_text(encoding="utf-8").splitlines(True):
                statement += line
                if sqlite3.complete_statement(statement):
                    conn.execute(statement)
                    statement = ""
        conn.execute("PRAGMA user_version=4")
    if version < 5:
        conn.execute("""CREATE TABLE zav_verified_accounts (
            cliente_id TEXT NOT NULL, user_id TEXT NOT NULL REFERENCES users(user_id),
            soggetto_id TEXT NOT NULL, premium INTEGER NOT NULL DEFAULT 0 CHECK(premium IN (0,1)),
            PRIMARY KEY(cliente_id,user_id),
            FOREIGN KEY(cliente_id,soggetto_id) REFERENCES subjects(cliente_id,soggetto_id))""")
        conn.execute("""CREATE TABLE zav_master_permissions (
            cliente_id TEXT NOT NULL, soggetto_id TEXT NOT NULL, registrazione_id TEXT NOT NULL,
            territory TEXT NOT NULL, capability TEXT NOT NULL CHECK(capability IN ('deliver','download_original')),
            valid_from TEXT NOT NULL, valid_to TEXT CHECK(valid_to IS NULL OR valid_to >= valid_from),
            evidence_sha256 TEXT NOT NULL CHECK(length(evidence_sha256)=64),
            PRIMARY KEY(cliente_id,soggetto_id,registrazione_id,territory,capability,valid_from),
            FOREIGN KEY(cliente_id,soggetto_id) REFERENCES subjects(cliente_id,soggetto_id),
            FOREIGN KEY(cliente_id,registrazione_id) REFERENCES recordings(cliente_id,registrazione_id))""")
        conn.execute("PRAGMA user_version=5")
    if version < 6:
        conn.execute("""CREATE TABLE IF NOT EXISTS zav_subject_verifications (
            verification_id TEXT PRIMARY KEY NOT NULL,
            cliente_id TEXT NOT NULL,
            soggetto_id TEXT NOT NULL,
            subject_type TEXT NOT NULL CHECK(subject_type IN ('individual','company')),
            status TEXT NOT NULL CHECK(status IN ('pending','verified','revoked','rejected')),
            proof_type TEXT NOT NULL,
            proof_sha256 TEXT NOT NULL CHECK(length(proof_sha256)=64),
            representative_soggetto_id TEXT,
            verified_at TEXT,
            revoked_at TEXT,
            revocation_reason TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY(cliente_id, soggetto_id) REFERENCES subjects(cliente_id, soggetto_id)
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS zav_account_representations (
            rep_id TEXT PRIMARY KEY NOT NULL,
            cliente_id TEXT NOT NULL,
            user_id TEXT NOT NULL REFERENCES users(user_id),
            soggetto_id TEXT NOT NULL,
            access_scope TEXT NOT NULL DEFAULT 'rightsholder' CHECK(access_scope IN ('operator','rightsholder','external_partner')),
            premium INTEGER NOT NULL DEFAULT 0 CHECK(premium IN (0,1)),
            status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','revoked')),
            evidence_sha256 TEXT NOT NULL CHECK(length(evidence_sha256)=64),
            valid_from TEXT NOT NULL,
            valid_to TEXT CHECK(valid_to IS NULL OR valid_to >= valid_from),
            revoked_at TEXT,
            revocation_reason TEXT,
            UNIQUE(cliente_id, user_id, soggetto_id),
            FOREIGN KEY(cliente_id, soggetto_id) REFERENCES subjects(cliente_id, soggetto_id)
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS zav_master_delegations (
            delegation_id TEXT PRIMARY KEY NOT NULL,
            cliente_id TEXT NOT NULL,
            grantor_soggetto_id TEXT NOT NULL,
            grantee_soggetto_id TEXT NOT NULL,
            registrazione_id TEXT NOT NULL,
            territory TEXT NOT NULL,
            capability TEXT NOT NULL CHECK(capability IN ('preview_listen','deliver','download_original')),
            can_subdelegate INTEGER NOT NULL DEFAULT 0 CHECK(can_subdelegate IN (0,1)),
            parent_delegation_id TEXT REFERENCES zav_master_delegations(delegation_id),
            evidence_sha256 TEXT NOT NULL CHECK(length(evidence_sha256)=64),
            valid_from TEXT NOT NULL,
            valid_to TEXT CHECK(valid_to IS NULL OR valid_to >= valid_from),
            status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','revoked')),
            revoked_at TEXT,
            revocation_reason TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY(cliente_id, grantor_soggetto_id) REFERENCES subjects(cliente_id, soggetto_id),
            FOREIGN KEY(cliente_id, grantee_soggetto_id) REFERENCES subjects(cliente_id, soggetto_id),
            FOREIGN KEY(cliente_id, registrazione_id) REFERENCES recordings(cliente_id, registrazione_id)
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS zav_client_plans (
            cliente_id TEXT PRIMARY KEY NOT NULL REFERENCES clients(cliente_id),
            plan_tier TEXT NOT NULL DEFAULT 'free' CHECK(plan_tier IN ('free','pro','enterprise')),
            max_tracks INTEGER NOT NULL DEFAULT 13 CHECK(max_tracks >= 1),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        )""")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_zav_rep_user ON zav_account_representations(user_id, cliente_id, status)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_zav_del_grantee ON zav_master_delegations(cliente_id, grantee_soggetto_id, registrazione_id, status)")
        conn.execute("PRAGMA user_version=6")
    if conn.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("Violazione dei collegamenti fra cataloghi, soggetti o repertori")
    if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise ValueError("Integrità SQLite non verificata")


def migrate_copy(source, target):
    def build(path):
        dst = sqlite3.connect(path)
        try:
            src = sqlite3.connect(Path(source).resolve().as_uri() + "?mode=ro", uri=True)
            try:
                src.backup(dst)
            finally:
                src.close()
            dst.execute("PRAGMA journal_mode=DELETE")
            dst.execute("BEGIN")
            migrate(dst)
            dst.commit()
        finally:
            dst.close()
    publish_new(target, build)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    args = parser.parse_args()
    migrate_copy(args.source, args.target)
