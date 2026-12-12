"""Durable state for tier generations and their CAS roots."""

from contextlib import contextmanager
from pathlib import Path
import sqlite3


_SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
    snapshot_id TEXT PRIMARY KEY, slug TEXT NOT NULL, tier TEXT NOT NULL CHECK(tier IN ('WARM','COLD')),
    state TEXT NOT NULL CHECK(state IN ('pending','committed','released')),
    source_id TEXT REFERENCES snapshots(snapshot_id),
    source_hash TEXT, cleanup_hot INTEGER NOT NULL DEFAULT 0,
    manifest_sha TEXT, created_at REAL NOT NULL,
    cleanup_legacy_tier TEXT, delete_verified INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS active_snapshots (
    slug TEXT PRIMARY KEY, snapshot_id TEXT NOT NULL UNIQUE REFERENCES snapshots(snapshot_id)
);
CREATE TABLE IF NOT EXISTS cas_blobs (
    sha256 TEXT PRIMARY KEY, quarantined_at REAL,
    deleting INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS snapshot_refs (
    snapshot_id TEXT NOT NULL REFERENCES snapshots(snapshot_id),
    sha256 TEXT NOT NULL REFERENCES cas_blobs(sha256),
    PRIMARY KEY(snapshot_id, sha256)
);
CREATE TABLE IF NOT EXISTS snapshot_lossless (
    snapshot_id TEXT NOT NULL REFERENCES snapshots(snapshot_id),
    sha256 TEXT NOT NULL,
    PRIMARY KEY(snapshot_id, sha256)
);
CREATE INDEX IF NOT EXISTS refs_by_blob ON snapshot_refs(sha256);
CREATE INDEX IF NOT EXISTS snapshots_by_slug ON snapshots(slug, state);
"""


class Catalog:
    def __init__(self, state_dir: Path):
        self.path = state_dir / "storage_v2.db"

    @contextmanager
    def connect(self, *, write=False):
        if not write and not self.path.exists():
            yield None
            return
        if write:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path if write else self.path.as_uri() + "?mode=ro", uri=not write)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA foreign_keys=ON")
            if write:
                connection.executescript(_SCHEMA)
                connection.execute("BEGIN IMMEDIATE")
            with connection:
                yield connection
        finally:
            connection.close()

    def active(self, slug=None):
        with self.connect() as c:
            if c is None:
                return []
            query = """SELECT s.* FROM active_snapshots a JOIN snapshots s USING(snapshot_id)
                       WHERE s.state='committed'"""
            return list(c.execute(query + " AND a.slug=?" if slug else query, (slug,) if slug else ()))

    def rows(self, slug=None):
        with self.connect() as c:
            if c is None:
                return []
            return list(c.execute("SELECT * FROM snapshots WHERE slug=?" if slug else "SELECT * FROM snapshots",
                                  (slug,) if slug else ()))

    def pending(self, slug, generation, tier, source_hash, source_id, legacy_tier, manifest_sha, digests, lossless, now):
        with self.connect(write=True) as c:
            c.execute(
                """INSERT INTO snapshots(snapshot_id,slug,tier,state,source_id,source_hash,cleanup_hot,
                          manifest_sha,created_at,cleanup_legacy_tier) VALUES(?,?,?,'pending',?,?,?,?,?,?)""",
                (generation, slug, tier, source_id, source_hash, int(source_hash is not None), manifest_sha, now, legacy_tier),
            )
            for digest in sorted(digests):
                c.execute(
                    """INSERT INTO cas_blobs(sha256) VALUES(?) ON CONFLICT(sha256)
                       DO UPDATE SET quarantined_at=NULL WHERE deleting=0""", (digest,),
                )
                if c.execute("SELECT deleting FROM cas_blobs WHERE sha256=?", (digest,)).fetchone()[0]:
                    from .storage_guard import StorageConflict

                    raise StorageConflict("Exclusão CAS ainda precisa de confirmação do RustFS")
                c.execute("INSERT INTO snapshot_refs VALUES(?,?)", (generation, digest))
            c.executemany("INSERT INTO snapshot_lossless VALUES(?,?)", ((generation, digest) for digest in sorted(lossless)))

    def commit(self, snapshot):
        with self.connect(write=True) as c:
            c.execute("UPDATE snapshots SET state='committed' WHERE snapshot_id=?", (snapshot["snapshot_id"],))
            c.execute(
                """INSERT INTO active_snapshots VALUES(?,?) ON CONFLICT(slug)
                   DO UPDATE SET snapshot_id=excluded.snapshot_id""", (snapshot["slug"], snapshot["snapshot_id"]),
            )
            if snapshot["tier"] == "COLD":
                previous = [r[0] for r in c.execute(
                    "SELECT snapshot_id FROM snapshots WHERE slug=? AND tier='WARM' AND state='committed'",
                    (snapshot["slug"],),
                )]
                self._release(c, previous)

    def release(self, ids):
        with self.connect(write=True) as c:
            self._release(c, ids)

    @staticmethod
    def _release(c, ids):
        for snapshot in ids:
            c.execute("DELETE FROM active_snapshots WHERE snapshot_id=?", (snapshot,))
            c.execute("DELETE FROM snapshot_refs WHERE snapshot_id=?", (snapshot,))
            c.execute("DELETE FROM snapshot_lossless WHERE snapshot_id=?", (snapshot,))
            c.execute("UPDATE snapshots SET state='released', cleanup_hot=0, cleanup_legacy_tier=NULL WHERE snapshot_id=?", (snapshot,))

    def cleanup_finished(self, generation):
        with self.connect(write=True) as c:
            c.execute("UPDATE snapshots SET cleanup_hot=0, cleanup_legacy_tier=NULL WHERE snapshot_id=?", (generation,))

    def authorize_cleanup(self, generation):
        with self.connect(write=True) as c:
            c.execute("UPDATE snapshots SET delete_verified=1 WHERE snapshot_id=?", (generation,))

    def refs(self) -> dict[str, set[str]]:
        result = {}
        with self.connect() as c:
            if c is not None:
                for row in c.execute("SELECT * FROM snapshot_refs"):
                    result.setdefault(row["snapshot_id"], set()).add(row["sha256"])
        return result

    def known_lossless(self, other_than_slug: str) -> set[str]:
        with self.connect() as c:
            if c is None:
                return set()
            if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='snapshot_lossless'").fetchone():
                return set()
            query = """SELECT DISTINCT l.sha256 FROM snapshot_lossless l
                       JOIN snapshots s USING(snapshot_id)
                       WHERE s.slug <> ? AND s.state = 'committed'"""
            return {row[0] for row in c.execute(query, (other_than_slug,))}
