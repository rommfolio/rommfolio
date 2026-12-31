"""Media claims survive missing files and are independent of ROM installation health."""
from pathlib import Path, PurePosixPath

from .filesystem import cleanup_directories, parent_directory, path_key, safe_path
from .verification import Member

MEDIA_INDEXES = tuple(
    f"CREATE INDEX IF NOT EXISTS {table}_{function} ON {table}({function}(path))"
    for table in ("media_files", "media_writes") for function in ("media_key", "media_slot")
)

MEDIA_SCHEMA = (
    "CREATE TABLE media_root (id INTEGER PRIMARY KEY CHECK(id=1), path TEXT NOT NULL) STRICT",
    """CREATE TABLE media_files (
        rom_id INTEGER NOT NULL, kind TEXT NOT NULL, path TEXT NOT NULL UNIQUE,
        size INTEGER NOT NULL CHECK(size >= 0), digest TEXT NOT NULL CHECK(digest != ''),
        PRIMARY KEY(rom_id,kind)) STRICT""",
    """CREATE TABLE media_cleanup (rom_id INTEGER PRIMARY KEY, operation TEXT NOT NULL) STRICT""",
    """CREATE TABLE media_moves (
        operation TEXT NOT NULL REFERENCES platform_moves(id) ON DELETE CASCADE,
        rom_id INTEGER NOT NULL, kind TEXT NOT NULL, inode TEXT, destination TEXT NOT NULL,
        PRIMARY KEY(rom_id,kind)) STRICT""",
    "CREATE TABLE media_dirs (path TEXT PRIMARY KEY) STRICT",
    """CREATE TABLE media_writes (
        rom_id INTEGER NOT NULL, kind TEXT NOT NULL, path TEXT NOT NULL UNIQUE,
        size INTEGER NOT NULL, digest TEXT NOT NULL, stage TEXT NOT NULL, inode TEXT NOT NULL,
        predecessor TEXT,
        CHECK((size = -1 AND digest = '') OR (size >= 0 AND digest != '')),
        PRIMARY KEY(rom_id,kind)) STRICT""",
    *MEDIA_INDEXES,
)


def recorded_root(db):
    row = db.execute("SELECT path FROM media_root").fetchone()
    return Path(row[0]) if row else None


def select_root(db, root):
    if root == recorded_root(db):
        return
    for table in ("media_root", "media_files", "media_dirs", "media_writes",
                  "media_cleanup", "media_moves"):
        db.execute(f"DELETE FROM {table}")
    if root is not None:
        db.execute("INSERT INTO media_root VALUES(1,?)", (str(root),))


def owned(db, rom_id, kind):
    row = db.execute("SELECT path,size,digest FROM media_files WHERE rom_id=? AND kind=?",
                     (rom_id, kind)).fetchone()
    if row:
        return Member(safe_path(row[0]), row[1], "sha256", row[2])


def _slot(path):
    return path_key(str(PurePosixPath(path).with_suffix("")))


def register_keys(db):
    db.create_function("media_key", 1, path_key, deterministic=True)
    db.create_function("media_slot", 1, _slot, deterministic=True)


def check_claim(db, rom_id, kind, path):
    """Probe exact/ancestor keys and a slash-bounded descendant range on each index."""
    keys = {path_key(safe_path(path)), _slot(path)}
    ancestors = set(keys)
    for key in keys:
        ancestors.update(str(p) for p in PurePosixPath(key).parents if p.name)
    placeholders = ",".join("?" for _ in ancestors)
    for table in ("media_files", "media_writes"):
        for function in ("media_key", "media_slot"):
            column = f"{function}(path)"
            ranges = " OR ".join(f"({column}>=? AND {column}<?)" for _ in keys)
            bounds = [key + suffix for key in keys for suffix in ("/", "0")]
            if db.execute(f"""SELECT 1 FROM {table}
                               WHERE ({column} IN ({placeholders}) OR {ranges})
                               AND (rom_id,kind) != (?,?) LIMIT 1""",
                          (*ancestors, *bounds, rom_id, kind)).fetchone():
                raise ValueError(f"Conflicting media path: {path}")


def identity(info):
    return f"{info.st_dev}:{info.st_ino}" if info else None


def record_directory(inventory, path):
    with inventory.transaction() as db:
        db.execute("INSERT OR IGNORE INTO media_dirs VALUES(?)", (path,))


def prune(inventory, root_fd, paths):
    parents = {str(parent) for path in paths for parent in PurePosixPath(path).parents}
    with inventory.transaction() as db:
        directories = parents.intersection(path for path, in db.execute("SELECT path FROM media_dirs"))
    cleanup_directories(root_fd, directories)
    with inventory.transaction() as db:
        for directory in directories:
            with parent_directory(root_fd, directory + "/check", missing_ok=True) as fd:
                if fd is None:
                    db.execute("DELETE FROM media_dirs WHERE path=?", (directory,))
