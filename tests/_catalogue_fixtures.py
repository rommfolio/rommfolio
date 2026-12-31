"""Build a snapshot without a server or on-disk cache."""
import sqlite3
from contextlib import closing
from time import time

from rommfolio.romm.catalogue import SCHEMA, _stage_game


def seed_catalogue(client, games, platform=1, *, platform_names=None):
    client.catalogue_revision = time()
    client.visibility_revision = None
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(SCHEMA)
        db.execute("INSERT INTO platform(id,name) VALUES (?, 'Platform')", (platform,))
        for game in games:
            row = {"platform_id": platform, "fs_name": f"{game['id']}.rom"} | game
            db.execute("INSERT OR IGNORE INTO platform(id,name) VALUES (?, 'Platform')",
                       (row["platform_id"],))
            _stage_game(db, row, None)
        if platform_names:
            db.executemany("UPDATE platform SET name=? WHERE id=?",
                           [(name, ident) for ident, name in platform_names.items()])
        db.execute("""INSERT INTO sync_state VALUES (1,?,
                       (SELECT count(*) FROM platform),(SELECT count(*) FROM game))""",
                   (client.catalogue_revision,))
        db.commit()
        client.memory_catalogue = db.serialize()
