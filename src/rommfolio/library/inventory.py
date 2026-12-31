"""SQLite inventory, operation journals and transactional destination reservations."""
import json
import re
import sqlite3
import uuid
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from threading import Lock
from typing import NamedTuple
from weakref import finalize

from .destinations import Layout, LibrarySelection, validate_layout
from .filesystem import PathClaims, path_key, safe_path
from .history import HISTORY_INDEXES, HISTORY_TABLE, TransferHistory
from .media_inventory import MEDIA_INDEXES, MEDIA_SCHEMA, check_claim, register_keys, select_root
from .results import RECOVERY_HINT, check_switch_cancelled
from .verification import Member, member_directories, quarantine_path

SCHEMA_VERSION = 15

INSTALLATION_TABLES = ("installs", "members", "created_dirs", "install_layout")
INVENTORY_SCHEMA = (
    *MEDIA_SCHEMA,
    """CREATE TABLE library_move (
        id INTEGER PRIMARY KEY CHECK(id=1), operation TEXT NOT NULL,
        target TEXT NOT NULL, removing INTEGER NOT NULL CHECK(removing IN (0,1)),
        member TEXT, inode TEXT) STRICT""",
    """CREATE TABLE install_layout (
        install_id INTEGER PRIMARY KEY REFERENCES installs(id) ON DELETE CASCADE,
        slug TEXT NOT NULL, folder TEXT NOT NULL) STRICT""",
    """CREATE TABLE move_layout (
        operation TEXT PRIMARY KEY REFERENCES platform_moves(id) ON DELETE CASCADE,
        payload TEXT NOT NULL) STRICT""",
    """CREATE TABLE download_attempts (
        operation_id TEXT PRIMARY KEY REFERENCES operations(id) ON DELETE CASCADE,
        history_id INTEGER, replacing INTEGER NOT NULL CHECK(replacing IN (0,1)), platform_folder TEXT NOT NULL,
        title TEXT NOT NULL, platform_id INTEGER, cover TEXT, gamelist_update TEXT) STRICT""",
    """CREATE TABLE gamelist_work (
        install_id INTEGER REFERENCES installs(id) ON DELETE CASCADE,
        kind TEXT NOT NULL CHECK(kind IN ('update','remove','move')),
        payload TEXT NOT NULL, UNIQUE(install_id,kind)) STRICT""",
    """CREATE TABLE replacement_members (
        operation_id TEXT NOT NULL REFERENCES download_attempts(operation_id) ON DELETE CASCADE,
        path TEXT NOT NULL, size INTEGER NOT NULL CHECK(size >= 0),
        algorithm TEXT NOT NULL CHECK(algorithm IN ('','crc','md5','sha1','sha256')),
        digest TEXT NOT NULL CHECK(algorithm != '' OR digest = ''),
        PRIMARY KEY(operation_id,path)) STRICT""",
    """CREATE TABLE library (
        id INTEGER PRIMARY KEY CHECK (id=1), root TEXT, generation INTEGER NOT NULL CHECK(generation >= 0)) STRICT""",
    """CREATE TABLE installs (
        id INTEGER PRIMARY KEY, rom_id INTEGER NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('pending','installed','missing','incomplete','modified','removing')),
        title TEXT NOT NULL, platform_id INTEGER, cover TEXT, UNIQUE(rom_id)) STRICT""",
    """CREATE TABLE members (
        install_id INTEGER NOT NULL REFERENCES installs(id) ON DELETE CASCADE,
        path TEXT NOT NULL, path_key TEXT NOT NULL UNIQUE, size INTEGER NOT NULL CHECK(size >= 0),
        algorithm TEXT NOT NULL CHECK(algorithm IN ('','crc','md5','sha1','sha256')),
        digest TEXT NOT NULL CHECK(algorithm != '' OR digest = ''), PRIMARY KEY(install_id,path)) STRICT""",
    """CREATE TABLE created_dirs (
        install_id INTEGER NOT NULL REFERENCES installs(id) ON DELETE CASCADE,
        path TEXT NOT NULL, PRIMARY KEY(install_id,path)) STRICT""",
    """CREATE TABLE operations (
        id TEXT PRIMARY KEY, install_id INTEGER NOT NULL UNIQUE
        REFERENCES installs(id) ON DELETE CASCADE,
        kind TEXT NOT NULL CHECK(kind IN ('single-file','multi-file','remove'))) STRICT""",
    """CREATE TABLE download_sets (
        operation_id TEXT PRIMARY KEY REFERENCES operations(id) ON DELETE CASCADE,
        target TEXT NOT NULL, stage TEXT NOT NULL) STRICT""",
    """CREATE TABLE platform_moves (
        id TEXT PRIMARY KEY, slug TEXT NOT NULL, source TEXT NOT NULL, target TEXT NOT NULL) STRICT""",
    HISTORY_TABLE,
    *HISTORY_INDEXES,
)


@dataclass(frozen=True)
class LocalInstallation:
    install_id: int
    rom_id: int
    root: str
    state: str
    title: str
    platform_id: int | None
    cover_path: str | None
    members: list[Member]


class InstalledGame(NamedTuple):
    rom_id: int
    title: str
    platform_id: int | None
    cover: str | None
    size: int
    filenames: str


class IncompatibleInventory(ValueError):
    def __init__(self, file):
        super().__init__(
            "The local inventory is incompatible with this version of Rommfolio or is damaged. "
            "Resetting it keeps your ROMs, saves, media files and settings intact.\n\n"
            "The reset clears your folder selection, installation and directory records, media "
            "ownership records, fingerprints, transfer history, reservations and pending recovery "
            "journals. Rommfolio won’t be able to resume interrupted operations.\n\n"
            "1. Open the inventory folder, then quit Rommfolio.\n\n"
            "2. Create a private backup folder outside your ROM library. "
            "Move this file into it, along with any matching "
            "files ending in -wal, -shm or -journal:\n"
            f"{file}\n\n"
            "3. Restart Rommfolio and select your existing ROM folder."
        )


class Inventory:
    def __init__(self, file):
        self.file = Path(file)
        self._listing_lock = Lock()
        self._listing_db = None
        self._listing_cache = None
        self.lock_file = self.file.with_name(self.file.name + ".download-lock")
        self.file.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.history = self._initialize()
        except sqlite3.DatabaseError as exc:
            if getattr(exc, "sqlite_errorcode", 0) & 255 in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
                raise IncompatibleInventory(self.file) from exc
            raise

    def _initialize(self):
        with self.transaction(immediate=True) as db:
            version, = db.execute("PRAGMA user_version").fetchone()
            objects = dict(db.execute("SELECT name,sql FROM sqlite_schema"))
            if version == SCHEMA_VERSION:
                # Compare the app-owned table definitions, including uniqueness and
                # cascade constraints relied on by reservations and journal cleanup.
                for statement in INVENTORY_SCHEMA:
                    if statement.startswith("CREATE TABLE"):
                        table = statement.split()[2]
                        actual = objects.get(table) or ""
                        if "".join(actual.lower().split()) != "".join(statement.lower().split()):
                            raise IncompatibleInventory(self.file)
                if self.read_selection(db) is None:
                    raise IncompatibleInventory(self.file)
                for index in (*MEDIA_INDEXES, *HISTORY_INDEXES):
                    db.execute(index)
                return TransferHistory(self, db)
            if version or objects:
                raise IncompatibleInventory(self.file)
            for statement in INVENTORY_SCHEMA:
                db.execute(statement)
            self.set_selection(db, None, 0)
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            return TransferHistory(self, db)

    @staticmethod
    def read_selection(db):
        row = db.execute("SELECT root,generation FROM library WHERE id=1").fetchone()
        if row is None:
            return None
        root, generation = row
        return LibrarySelection(Path(root) if root is not None else None, generation)

    def selection(self):
        with closing(self.connect()) as db:
            return self.read_selection(db)

    @staticmethod
    def set_selection(db, root, generation):
        db.execute("""INSERT INTO library VALUES(1,?,?)
                      ON CONFLICT(id) DO UPDATE SET root=excluded.root,generation=excluded.generation""",
                   (str(root) if root is not None else None, generation))

    @staticmethod
    def _has_pending(db, schema="main"):
        return db.execute(f"""
            SELECT 1 FROM {schema}.operations UNION ALL SELECT 1 FROM {schema}.platform_moves
            UNION ALL SELECT 1 FROM {schema}.library_move
        """).fetchone() is not None

    def has_pending_work(self, *, include_media=True):
        with closing(self.connect()) as db:
            return self._has_pending(db) or (include_media and db.execute(
                "SELECT 1 FROM media_writes UNION ALL SELECT 1 FROM media_cleanup").fetchone() is not None)

    def pending_library_move(self):
        with closing(self.connect()) as db:
            return db.execute("SELECT operation,target,removing,member,inode FROM library_move").fetchone()

    def check_no_library_move(self):
        if self.pending_library_move():
            raise ValueError(f"Finish the interrupted ROM folder move first. {RECOVERY_HINT}")

    def pending_work_kinds(self):
        with closing(self.connect()) as db:
            return {kind for kind, in db.execute("""
                SELECT kind FROM operations UNION SELECT 'move' FROM platform_moves
                UNION SELECT 'ROM folder move' FROM library_move
            """)}

    def replace_library(self, candidate, *, expected, cancel=None, reset_server=False):
        """Publish a scanned candidate and its selected root in one transaction."""
        with self.transaction(immediate=True) as db:
            check_switch_cancelled(cancel)
            current = self.read_selection(db)
            if current is None or current != expected:
                raise ValueError("The selected ROM library changed. Choose the folder again.")
            if self._has_pending(db):
                raise ValueError(f"Finish pending operations before switching ROM folders. {RECOVERY_HINT}")
            db.execute("ATTACH DATABASE ? AS candidate", (str(candidate.file),))
            row = db.execute("SELECT root FROM candidate.library WHERE id=1").fetchone()
            if row is None or self._has_pending(db, "candidate"):
                raise ValueError("The scanned ROM library is not ready to publish.")
            root = Path(row[0]) if row[0] is not None else None
            if (reset_server and root != current.root) or (not reset_server and root is None):
                raise ValueError("Unexpected ROM library selection.")
            selection = LibrarySelection(root, current.generation + 1)
            if reset_server:
                db.execute("DELETE FROM transfer_history")
            # Members, directory records and old path claims are owned by the
            # installations. The cascade and new selection are one commit.
            db.execute("DELETE FROM gamelist_work")
            select_root(db, None)
            db.execute("DELETE FROM installs")
            for table in INSTALLATION_TABLES:
                db.execute(f"INSERT INTO {table} SELECT * FROM candidate.{table}")
            self.set_selection(db, selection.root, selection.generation)
            check_switch_cancelled(cancel)
        return selection

    def connect(self):
        db = sqlite3.connect(self.file, timeout=10)
        register_keys(db)
        db.execute("PRAGMA foreign_keys=ON")
        return db

    @contextmanager
    def transaction(self, *, immediate=False):
        """Caller-owned transaction for operations combining checks and journal writes.

        Methods accepting db participate without committing. Other mutation methods
        own short transactions; call them outside this context.
        """
        with closing(self.connect()) as db, db:
            if immediate:
                db.execute("BEGIN IMMEDIATE")
            yield db

    def statuses(self, rom_ids):
        """Read only the recorded status for each requested ROM."""
        rom_ids = tuple(rom_ids)
        if not rom_ids:
            return {}
        # A refresh can cover every loaded page, beyond SQLite's variable limit.
        with closing(self.connect()) as db:
            return dict(db.execute("""
                SELECT rom_id,state FROM installs WHERE rom_id IN (SELECT value FROM json_each(?))
            """, (json.dumps(rom_ids),)))

    def entries(self, rom_id=None, *, install_id=None) -> list[LocalInstallation]:
        """Read recorded installations and members; no filesystem reconciliation."""
        filters = [(column, value) for column, value in
                   (("rom_id", rom_id), ("id", install_id))
                   if value is not None]
        where = " AND ".join(f"i.{column}=?" for column, _ in filters) or "1"
        return self._selected_entries(where, tuple(value for _, value in filters))

    def installed_by_rom_ids(self, rom_ids) -> list[LocalInstallation]:
        return self._selected_entries(
            "i.state='installed' AND i.rom_id IN (SELECT value FROM json_each(?))",
            (json.dumps(tuple(rom_ids)),))

    def installed_on_platforms(self, platform_ids) -> list[LocalInstallation]:
        return self._selected_entries(
            "i.state='installed' AND i.platform_id IN (SELECT value FROM json_each(?))",
            (json.dumps(tuple(platform_ids)),))

    def library_problems(self) -> list[LocalInstallation]:
        """List recorded problems without checking the files again."""
        problems = self._selected_entries("i.state IN ('missing', 'incomplete', 'modified')")
        problems.sort(key=lambda entry: (entry.title.casefold(), entry.install_id))
        return problems

    def _selected_entries(self, where, parameters=()):
        with self.transaction() as db:
            db.execute("BEGIN")
            selection = self.read_selection(db)
            if selection is None or selection.root is None:
                return []
            return self._read_entries(db, str(selection.root), where, parameters)

    def platform_download_counts(self):
        with closing(self.connect()) as db:
            return dict(db.execute("""
                SELECT platform_id, COUNT(*) FROM installs
                WHERE state='installed'
                GROUP BY platform_id
            """))

    def installed_games(self, platform_id=None):
        """Reuse immutable listing fields until another connection commits."""
        # data_version is comparable only on the same connection. Serialize
        # workers here and never hold a read transaction between requests.
        with self._listing_lock:
            if self._listing_db is None:
                self._listing_db = sqlite3.connect(self.file, timeout=10, check_same_thread=False)
                finalize(self, self._listing_db.close)
            db = self._listing_db
            with db:
                db.execute("BEGIN")
                key = db.execute("PRAGMA data_version").fetchone(), platform_id
                if self._listing_cache is None or self._listing_cache[0] != key:
                    self._listing_cache = key, self._listing_games(db, platform_id)
                return self._listing_cache[1]

    def _listing_games(self, db, platform_id):
        selection = self.read_selection(db)
        if selection is None or selection.root is None:
            return ()
        rows = db.execute("""
            SELECT i.rom_id, i.title, i.platform_id, i.cover, sum(m.size), group_concat(m.path, char(10))
            FROM installs i
            LEFT JOIN members m ON m.install_id=i.id
            WHERE i.state='installed' AND (? IS NULL OR i.platform_id=?) GROUP BY i.id
        """, (platform_id, platform_id))
        games = []
        for ident, title, platform, cover, size, paths in rows:
            names = "\n".join(path.rpartition("/")[2] for path in (paths or "").splitlines())
            games.append(InstalledGame(ident, title or names.partition("\n")[0] or "ROM",
                                       platform, cover, size or 0, names))
        return tuple(games)

    @staticmethod
    def _read_entries(db, root, where, parameters):
        rows = db.execute(f"""
            SELECT i.id,i.rom_id,i.state,i.title,i.platform_id,i.cover,
                   m.path,m.size,m.algorithm,m.digest
            FROM installs i
            LEFT JOIN members m ON m.install_id=i.id
            WHERE {where}
            ORDER BY i.id,m.path
        """, parameters)
        result = []
        for ident, game, state, title, platform, cover, path, size, algorithm, digest in rows:
            if not result or result[-1].install_id != ident:
                result.append(LocalInstallation(
                    install_id=ident, rom_id=game, root=root, state=state,
                    title=title or (PurePosixPath(path).name if path else "ROM"),
                    platform_id=platform, cover_path=cover, members=[]))
            if path is not None:
                result[-1].members.append(Member(path, size, algorithm, digest))
        return result

    def members(self, db, install_id):
        return [Member(*row) for row in db.execute(
            "SELECT path,size,algorithm,digest FROM members WHERE install_id=? ORDER BY path", (install_id,))]

    def pending_operation(self, db, install_id, kind=None):
        return db.execute("""SELECT id,kind FROM operations WHERE install_id=?
                             AND (? IS NULL OR kind=?)""", (install_id, kind, kind)).fetchone()

    @staticmethod
    def _replacing(db, operation):
        return db.execute("SELECT 1 FROM download_attempts WHERE operation_id=? AND replacing",
                          (operation,)).fetchone() is not None

    def download_members(self, db, operation, install_id):
        if self._replacing(db, operation):
            return [Member(*row) for row in db.execute("""
                SELECT path,size,algorithm,digest FROM replacement_members
                WHERE operation_id=? ORDER BY path""", (operation,))]
        return self.members(db, install_id)

    def pending_single_files(self):
        with closing(self.connect()) as db:
            return [(operation, m.path, m.size, m.algorithm, m.digest)
                    for operation, install_id in db.execute(
                        "SELECT id,install_id FROM operations WHERE kind='single-file'")
                    for m in self.download_members(db, operation, install_id)]

    def pending_download_sets(self):
        with closing(self.connect()) as db:
            return db.execute("""
                SELECT o.id,o.install_id,s.target,s.stage FROM operations o
                LEFT JOIN download_sets s ON s.operation_id=o.id WHERE o.kind='multi-file'
            """).fetchall()

    def pending_removals(self):
        with closing(self.connect()) as db:
            return dict(db.execute("SELECT install_id,id FROM operations WHERE kind='remove'"))

    def has_media(self, rom_id):
        with closing(self.connect()) as db:
            return db.execute("SELECT 1 FROM media_files WHERE rom_id=? LIMIT 1", (rom_id,)).fetchone() is not None

    def pending_gamelists(self):
        with closing(self.connect()) as db:
            return db.execute("SELECT count(*) FROM gamelist_work").fetchone()[0]

    @staticmethod
    def set_gamelist_update(db, install_id, payload):
        db.execute("DELETE FROM gamelist_work WHERE install_id=? AND kind='update'", (install_id,))
        if payload is not None:
            db.execute("INSERT INTO gamelist_work VALUES(?,'update',?)", (install_id, payload))

    def complete_operation(self, operation):
        """Commit the verified installation, history and journal deletion together."""
        with self.transaction(immediate=True) as db:
            attempt = db.execute("""
                SELECT o.install_id,a.replacing,a.platform_folder,a.title,a.platform_id,a.cover,a.history_id,a.gamelist_update
                FROM operations o LEFT JOIN download_attempts a ON a.operation_id=o.id
                WHERE o.id=?""", (operation,)).fetchone()
            if not attempt:
                return
            install_id, replacing, folder, title, platform, cover, history_id, update = attempt
            if replacing:
                members = self.download_members(db, operation, install_id)
                self._record_members(db, install_id, members, folder)
                db.execute("UPDATE installs SET state='installed',title=?,platform_id=?,cover=? WHERE id=?",
                           (title, platform, cover, install_id))
            else:
                db.execute("UPDATE installs SET state='installed' WHERE id=?", (install_id,))
            self.set_gamelist_update(db, install_id, update)
            if history_id is not None:
                self.history.record_download(db, history_id, install_id)
            db.execute("DELETE FROM operations WHERE id=?", (operation,))

    def record_member_digest(self, operation, path, algorithm, digest):
        with self.transaction(immediate=True) as db:
            if self._replacing(db, operation):
                db.execute("""UPDATE replacement_members SET algorithm=?,digest=?
                              WHERE path=? AND operation_id=?""", (algorithm, digest, path, operation))
            else:
                db.execute("""UPDATE members SET algorithm=?,digest=? WHERE path=? AND install_id IN
                              (SELECT install_id FROM operations WHERE id=?)""",
                           (algorithm, digest, path, operation))

    def record_download_set(self, db, operation, target, stage):
        """Participates in the caller's library-check transaction; does not commit."""
        db.execute("INSERT INTO download_sets VALUES(?,?,?)", (operation, target, stage))

    def created_directories(self, install_id):
        """Read journaled directory candidates, including manifest parents."""
        with closing(self.connect()) as db:
            return [row[0] for row in db.execute(
                "SELECT path FROM created_dirs WHERE install_id=?", (install_id,))]

    @staticmethod
    def record_member_directories(db, install_id, members, platform_folder):
        # created_dirs tracks empty-directory cleanup candidates, not ownership.
        # Never include ancestors above the mapped platform, even if we created them.
        directories = member_directories(members, platform_folder)
        if not directories:
            return
        db.execute("DELETE FROM created_dirs WHERE install_id=?", (install_id,))
        db.executemany("INSERT INTO created_dirs VALUES(?,?)",
                       [(install_id, path) for path in directories])

    @staticmethod
    def validate_fingerprints(members):
        if not members:
            raise ValueError("No recorded files to verify.")
        lengths = {"sha256": 64, "sha1": 40, "md5": 32, "crc": 8}
        for member in members:
            path = PurePosixPath(safe_path(member.path))
            if (type(member.size) is not int or member.size < 0
                    or not isinstance(member.digest, str)
                    or len(member.digest) != lengths.get(member.algorithm)
                    or not re.fullmatch("[0-9a-f]+", member.digest)):
                raise ValueError(f"No trusted fingerprint for {path}.")

    def check_recorded_entry(self, db, selection, entry):
        if self.available_entry(db, selection, entry.install_id) != entry:
            raise ValueError("Installation changed. Refresh and review the file list again.")

    def available_entry(self, db, selection, install_id):
        if self.read_selection(db) != selection:
            raise ValueError("The selected ROM library changed. Refresh and try again.")
        entries = self._read_entries(db, str(selection.root), "i.id=?", (install_id,))
        if not entries:
            raise ValueError("Installation changed. Refresh and review the file list again.")
        entry, = entries
        if self.pending_operation(db, entry.install_id):
            raise ValueError(f"An operation is already pending. {RECOVERY_HINT}")
        for source, target in db.execute("SELECT source, target FROM platform_moves"):
            folders = PathClaims((path_key(source), path_key(target)))
            if folders.overlaps(path_key(member.path) for member in entry.members):
                raise ValueError(f"Platform folder move pending. {RECOVERY_HINT} Review the file list again.")
        return entry

    def validate_removal(self, db, install_id, operation):
        """Check the entire journal before any member can be moved or deleted."""
        if "/" in safe_path(operation):
            raise ValueError("Invalid removal operation ID.")
        members = self.members(db, install_id)
        if not members:
            raise ValueError("No recorded files to remove.")
        claims = PathClaims(self.claimed_path_keys(db, install_id))
        self.validate_fingerprints(members)
        for member in members:
            path = PurePosixPath(member.path)
            for candidate in (path, quarantine_path(operation, member.path)):
                keys = (path_key(str(candidate)),)
                if claims.overlaps(keys):
                    raise ValueError(f"Conflicting removal reservation: {candidate}")
                claims.add(keys)
        return members

    def begin_removal(self, install_id, *, platform_folder=None, gamelist=None):
        """Reserve removal atomically before touching any files."""
        with self.transaction(immediate=True) as db:
            if self.pending_operation(db, install_id):
                raise ValueError(f"An operation is already pending. {RECOVERY_HINT}")
            operation = self.record_operation(db, install_id, "remove")
            if gamelist:
                gamelist["operation"] = operation
                db.execute("INSERT INTO gamelist_work VALUES(?,'remove',?)", (install_id, json.dumps(gamelist)))
            members = self.validate_removal(db, install_id, operation)
            if platform_folder is not None:
                self.record_member_directories(db, install_id, members, platform_folder)
            db.execute("UPDATE installs SET state='removing' WHERE id=?", (install_id,))
        return operation

    def finish_removal(self, entry, operation, blocked):
        install_id = entry.install_id
        with self.transaction() as db:
            if self.pending_operation(db, install_id, kind="remove") != (operation, "remove"):
                raise ValueError("Removal journal changed before completion.")
            if blocked:
                db.execute("DELETE FROM gamelist_work WHERE kind='remove' AND install_id=?", (install_id,))
                db.execute("UPDATE installs SET state='modified' WHERE id=?", (install_id,))
                db.execute("DELETE FROM operations WHERE id=?", (operation,))
            else:
                db.execute("UPDATE gamelist_work SET install_id=NULL WHERE kind='remove' AND install_id=?", (install_id,))
                self.history.record_removal(db, entry)
                db.execute("""INSERT OR IGNORE INTO media_cleanup
                              SELECT rom_id,? FROM media_files WHERE rom_id=?""", (operation, entry.rom_id))
                db.execute("DELETE FROM installs WHERE id=?", (install_id,))

    def pending_moves(self):
        with closing(self.connect()) as db:
            return db.execute("SELECT * FROM platform_moves").fetchall()

    def check_move_reservations(self, db, source, target, *, recovering=False):
        """Validate ownership inside the caller's BEGIN IMMEDIATE transaction."""
        source_claim = PathClaims((path_key(source),))
        target_claim = PathClaims((path_key(target),))
        records = db.execute("""
            SELECT i.id,m.path,m.path_key,o.id,o.kind
            FROM installs i JOIN members m ON m.install_id=i.id
            LEFT JOIN operations o ON o.install_id=i.id
        """)
        affected = set()
        folders = set()
        for install_id, path, key, operation, kind in records:
            keys = [key]
            if kind == "remove":
                keys.append(path_key(str(quarantine_path(operation, path))))
            if source != target and target_claim.overlaps(keys):
                if not recovering:
                    raise ValueError("Another installation uses this folder.")
                folder = target
            elif source_claim.overlaps(keys):
                folder = source
            else:
                continue
            if not path.startswith(folder + "/"):
                raise ValueError("Another installation uses this folder.")
            if operation is not None:
                raise ValueError(f"Finish pending operations before changing this platform folder. {RECOVERY_HINT}")
            affected.add(install_id)
            folders.add(folder)
        # A crash after remap_paths leaves all claims at the destination, never split.
        if len(folders) > 1:
            raise ValueError("Conflicting installation records in both platform folders.")
        recorded = next(iter(folders), source)
        members = []
        directories = set()
        for install_id in affected:
            group = self.members(db, install_id)
            self.validate_fingerprints(group)
            parents = member_directories(group, recorded)
            if not parents:
                raise ValueError("Installation spans multiple platform folders.")
            members.extend(group)
            directories.update(path for path, in db.execute(
                "SELECT path FROM created_dirs WHERE install_id=?", (install_id,)) if path in parents)
        claims = PathClaims(path_key(m.path) for m in members)
        if len(claims.paths) != len(members) or not claims.paths.isdisjoint(claims.parents):
            raise ValueError("Conflicting managed ROM paths.")
        return recorded, members, directories

    def record_move(self, db, move):
        """Participates in the caller's reservation transaction; does not commit."""
        db.execute("INSERT INTO platform_moves VALUES(?,?,?,?)", move)

    def remap_paths(self, source, target):
        """Atomically rewrite member and created-directory paths after a folder move."""
        with self.transaction(immediate=True) as db:
            for rom_id, kind, path in db.execute("""
                    SELECT rom_id,kind,destination FROM media_files JOIN media_moves USING(rom_id,kind)
                    JOIN platform_moves ON operation=platform_moves.id WHERE source=? AND target=?""",
                    (source, target)).fetchall():
                check_claim(db, rom_id, kind, path)
                db.execute("UPDATE media_files SET path=? WHERE rom_id=? AND kind=?",
                           (path, rom_id, kind))
            db.execute("""DELETE FROM media_moves WHERE operation IN
                          (SELECT id FROM platform_moves WHERE source=? AND target=?)""", (source, target))
            if source == target:
                return
            for table in ("members", "created_dirs"):
                rows = db.execute(f"SELECT install_id,path FROM {table}").fetchall()
                for install_id, path in rows:
                    if path == source or path.startswith(source + "/"):
                        updated = target + path[len(source):]
                        if table == "members":
                            db.execute("UPDATE members SET path=?,path_key=? WHERE install_id=? AND path=?",
                                       (updated, path_key(updated), install_id, path))
                        else:
                            db.execute("UPDATE created_dirs SET path=? WHERE install_id=? AND path=?",
                                       (updated, install_id, path))

    def complete_move(self, ident):
        """Clear the journal only after paths and settings have both been persisted."""
        with self.transaction() as db:
            row = db.execute("SELECT payload FROM move_layout WHERE operation=?", (ident,)).fetchone()
            if row:
                data = json.loads(row[0])
                target = data["target"]
                db.execute("UPDATE install_layout SET folder=? WHERE slug=?",
                           (target["folder"], target["slug"]))
                db.execute("""UPDATE gamelist_work SET payload=json_set(payload,'$.folder',?)
                              WHERE kind='update' AND json_extract(payload,'$.slug')=?""",
                           (target["folder"], target["slug"]))
                if work := data.get("work"):
                    work["operation"] = ident
                    db.execute("INSERT INTO gamelist_work VALUES(NULL,'move',?)", (json.dumps(work),))
            db.execute("DELETE FROM platform_moves WHERE id=?", (ident,))

    def stored_fingerprints(self, rom_id):
        with closing(self.connect()) as db:
            return dict(db.execute("""
                SELECT m.path,m.digest FROM members m JOIN installs i ON i.id=m.install_id
                WHERE i.rom_id=? AND m.algorithm='sha256'
            """, (rom_id,)))

    def installation_id(self, db, rom_id):
        existing = db.execute("SELECT id FROM installs WHERE rom_id=?", (rom_id,)).fetchone()
        return existing[0] if existing else None

    def member_path_keys(self, db, install_id):
        return {key for (key,) in db.execute(
            "SELECT path_key FROM members WHERE install_id=?", (install_id,))}

    def claimed_path_keys(self, db, exclude_install_id):
        keys = [key for (key,) in db.execute("""
            SELECT path_key FROM members WHERE install_id != ?
        """, (exclude_install_id,))]
        keys.extend(self._quarantine_keys(db, exclude_install_id))
        return keys

    def conflicts_with_members(self, db, paths, exclude_install_id):
        """Probe a preflight destination inside the reservation transaction."""
        wanted = PathClaims(paths)
        for key in wanted.paths | wanted.parents:
            if db.execute("SELECT 1 FROM members WHERE path_key=? AND install_id!=?",
                          (key, exclude_install_id)).fetchone():
                return True
        # In binary order, [key + '/', key + '0') covers only descendants.
        for key in wanted.paths:
            if db.execute("SELECT 1 FROM members WHERE path_key>=? AND path_key<? AND install_id!=? LIMIT 1",
                          (key + "/", key + "0", exclude_install_id)).fetchone():
                return True
        return wanted.overlaps(self._quarantine_keys(db, exclude_install_id))

    @staticmethod
    def _quarantine_keys(db, exclude_install_id):
        # The journal reserves both names even while one of them is absent.
        for operation, path in db.execute("""
                SELECT o.id,m.path FROM operations o JOIN members m USING(install_id)
                WHERE o.kind='remove' AND o.install_id != ?""", (exclude_install_id,)):
            yield path_key(str(quarantine_path(operation, path)))

    @staticmethod
    def layouts(db):
        return {ident: Layout(*values) for ident, *values in db.execute(
            """SELECT DISTINCT platform_id,slug,folder FROM install_layout
               JOIN installs ON installs.id=install_id""")}

    def install_layout(self, install_id):
        with closing(self.connect()) as db:
            row = db.execute("SELECT slug,folder FROM install_layout WHERE install_id=?",
                             (install_id,)).fetchone()
        return Layout(*row) if row else None

    def platform_layouts(self):
        with closing(self.connect()) as db:
            return self.layouts(db)

    def record_layout(self, db, install_id, platform_id, layout, *, checked=False):
        if layout is None:
            return
        if not checked:
            layouts = self.layouts(db)
            current = layouts.pop(platform_id, None)
            if current and current != layout:
                raise ValueError("Platform layout changed. Review the mapping in Preferences.")
            validate_layout(layout, layouts.values())
        db.execute("INSERT OR REPLACE INTO install_layout VALUES(?,?,?)",
                   (install_id, layout.slug, layout.folder))

    def record_installation(self, db, game, members, platform_folder, *, state):
        """Write the installation and its metadata in the caller's reservation transaction."""
        install_id, = db.execute("""
            INSERT INTO installs(rom_id,state,title,platform_id,cover) VALUES(?,?,?,?,?)
            ON CONFLICT(rom_id) DO UPDATE SET state=excluded.state, title=excluded.title,
                platform_id=excluded.platform_id, cover=excluded.cover
            RETURNING id
        """, (game["id"], state, game.get("name") or game["fs_name"], game.get("platform_id"),
              game.get("path_cover_small"))).fetchone()
        self._record_members(db, install_id, members, platform_folder)
        return install_id

    def _record_members(self, db, install_id, members, platform_folder):
        db.execute("DELETE FROM members WHERE install_id=?", (install_id,))
        db.executemany("INSERT INTO members VALUES(?,?,?,?,?,?)",
                       [(install_id, m.path, path_key(m.path), m.size, m.algorithm, m.digest)
                        for m in members])
        self.record_member_directories(db, install_id, members, platform_folder)

    def record_operation(self, db, install_id, kind):
        operation = uuid.uuid4().hex
        db.execute("INSERT INTO operations VALUES(?,?,?)", (operation, install_id, kind))
        return operation

    def reserve_download(self, db, install_id, kind, game, members, platform_folder, history_id, gamelist_update=None):
        replacing = install_id is not None
        if not replacing:
            install_id = self.record_installation(db, game, members, platform_folder, state="pending")
        operation = self.record_operation(db, install_id, kind)
        db.execute("INSERT INTO download_attempts VALUES(?,?,?,?,?,?,?,?)",
                   (operation, history_id, replacing, platform_folder, game.get("name") or game["fs_name"],
                    game.get("platform_id"), game.get("path_cover_small"), gamelist_update))
        if replacing:
            db.executemany("INSERT INTO replacement_members VALUES(?,?,?,?,?)",
                           [(operation, m.path, m.size, m.algorithm, m.digest) for m in members])
        return operation

    def release(self, operation):
        """Discard the attempt, deleting only installations created by preflight."""
        with self.transaction(immediate=True) as db:
            if self._replacing(db, operation):
                db.execute("DELETE FROM operations WHERE id=?", (operation,))
            else:
                db.execute("""DELETE FROM installs WHERE id IN
                           (SELECT install_id FROM operations WHERE id=? AND kind!='remove')""", (operation,))
