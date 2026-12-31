"""Transfer history in the library inventory database."""
from contextlib import closing
from dataclasses import dataclass
from time import time

SECONDS_PER_DAY = 24 * 60 * 60

HISTORY_TABLE = """CREATE TABLE transfer_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT, rom_id INTEGER NOT NULL,
        title TEXT NOT NULL, platform_id INTEGER, platform TEXT, cover TEXT, size INTEGER CHECK(size >= 0),
        added INTEGER NOT NULL, finished INTEGER, state TEXT NOT NULL
        CHECK(state IN ('active','failed','downloaded','removed')), message TEXT NOT NULL,
        media_result TEXT) STRICT"""
HISTORY_INDEXES = (
    "CREATE INDEX IF NOT EXISTS transfer_history_order ON transfer_history((state='active') DESC, id DESC)",
    "CREATE INDEX IF NOT EXISTS transfer_history_failed ON transfer_history(rom_id) WHERE state='failed'",
)


@dataclass(frozen=True)
class TransferEvent:
    id: int
    rom_id: int
    title: str
    platform_id: int | None
    platform: str | None
    cover_path: str | None
    size: int | None
    added: int
    state: str
    message: str
    media_result: str | None = None

    @property
    def status_label(self):
        if self.state != "downloaded":
            return {"queued": "Queued", "active": "Starting…", "failed": "Failed", "removed": "Removed"}[self.state]
        if self.media_result == "incomplete":
            return "ROM Downloaded · Media Incomplete"
        return "ROM + Media Downloaded" if self.media_result == "complete" else "ROM Downloaded"

    @property
    def history_key(self):
        return self.state == "active", self.id


class TransferHistory:
    def __init__(self, inventory, db):
        self._inventory = inventory
        # AUTOINCREMENT keeps new downloads above this boundary even if recovery runs late.
        self._startup_transfer_id, = db.execute("SELECT COALESCE(MAX(id), 0) FROM transfer_history").fetchone()

    def batch(self, size, *, before=None, through=None):
        """Read older events, or refresh through the last displayed key in one snapshot."""
        if size <= 0:
            raise ValueError("Batch size must be positive.")
        query = """
            SELECT id,rom_id,title,platform_id,platform,cover,size,added,state,message,media_result
            FROM transfer_history
        """
        params = []
        if before is not None and not before[0]:
            # Once past active rows SQLite can seek directly to the next ID.
            query += " WHERE (state='active')=0 AND id<? ORDER BY id DESC"
            params.append(before[1])
        else:
            if before is not None:
                query += " WHERE ((state='active'), id) < (?, ?)"
                params.extend(before)
            query += " ORDER BY (state='active') DESC, id DESC"
        with closing(self._inventory.connect()) as db:
            rows = db.execute(query, params)
            entries = [TransferEvent(*row) for row in rows.fetchmany(size)]
            # Don't evict a selected tail row when new transfers arrive.
            while through and entries and entries[-1].history_key > through:
                row = rows.fetchone()
                if row is None:
                    break
                entries.append(TransferEvent(*row))
            return entries, rows.fetchone() is not None

    def start(self, game, platform, size):
        with self._inventory.transaction(immediate=True) as db:
            # Starting another attempt supersedes the outstanding failure for this game.
            db.execute("DELETE FROM transfer_history WHERE rom_id=? AND state='failed'",
                       (game["id"],))
            return db.execute("""
                INSERT INTO transfer_history(rom_id,title,platform_id,platform,cover,size,added,state,message)
                VALUES(?,?,?,?,?,?,?,'active','')
            """, (game["id"], game.get("name") or game["fs_name"], platform["id"],
                  platform.get("title") or platform.get("fs_slug"), game.get("path_cover_small"),
                  size, int(time()))).lastrowid

    def finish(self, event_id, state, message, size=None, media_result=None):
        with self._inventory.transaction() as db:
            if state == "downloaded":
                db.execute("UPDATE transfer_history SET message=?,media_result=? WHERE id=? AND state='downloaded'",
                           (message, media_result, event_id))
            db.execute("""
                UPDATE transfer_history SET state=?, message=?, finished=?, size=COALESCE(?,size), media_result=?
                WHERE id=? AND state='active'
            """, (state, message, int(time()), size, media_result, event_id))

    def prepare(self, retention_days):
        now = int(time())
        with self._inventory.transaction() as db:
            if retention_days > 0:
                db.execute("DELETE FROM transfer_history WHERE finished <= ? AND state IN ('downloaded', 'removed')",
                           (now - retention_days * SECONDS_PER_DAY,))
            db.execute("""
                UPDATE transfer_history SET state='failed', message='Download interrupted.', finished=?
                WHERE state='active' AND id <= ?
            """, (now, self._startup_transfer_id))

    def dismiss(self, event_id):
        with self._inventory.transaction() as db:
            db.execute("DELETE FROM transfer_history WHERE id=? AND state!='active'",
                       (event_id,))

    def clear(self):
        with self._inventory.transaction() as db:
            db.execute("DELETE FROM transfer_history")

    @staticmethod
    def record_download(db, history_id, install_id):
        # Recovery can run before or after startup marks interrupted transfers failed.
        db.execute("""
            UPDATE transfer_history SET state='downloaded', message='Download complete.', finished=?,
                size=(SELECT SUM(size) FROM members WHERE install_id=?)
            WHERE id=? AND state IN ('active','failed')""", (int(time()), install_id, history_id))

    @staticmethod
    def record_removal(db, entry):
        now = int(time())
        db.execute("""
            INSERT INTO transfer_history(rom_id,title,platform_id,cover,size,added,finished,state,message)
            VALUES(?,?,?,?,?,?,?,'removed','')
        """, (entry.rom_id, entry.title, entry.platform_id, entry.cover_path,
              sum(member.size for member in entry.members), now, now))
