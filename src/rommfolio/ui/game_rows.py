"""Absolute game positions: GTK owns live items, the viewport owns game data."""

from ..romm.client import DEFAULT_BATCH_SIZE
from .gtk import Gio, GObject


class Positions(GObject.Object, Gio.ListModel):
    """Keep identity while GTK references an item, not for the entire catalogue."""

    def __init__(self, count=0):
        super().__init__()
        self.count = count
        self.items = {}

    def resize(self, count):
        previous, self.count = self.count, count
        shared = min(previous, count)
        if previous != count:
            self.items_changed(shared, previous - shared, count - shared)
        return shared

    def do_get_item_type(self):
        return GObject.Object

    def do_get_n_items(self):
        return self.count

    def do_get_item(self, index):
        if index >= self.count:
            return None
        # GTK may outlive the Python wrapper. Track the native reference so
        # SingleSelection and the view always receive the same live object.
        if index in self.items:
            return self.items[index]()
        item = GObject.Object()
        self.items[index] = item.weak_ref(self.items.__delitem__, index)
        return item


def batch_start(index):
    return index - index % DEFAULT_BATCH_SIZE


def loaded_rows(rows):
    return rows.loaded.items() if isinstance(rows, GameRows) else enumerate(rows)


class GameRows:
    def __init__(self, total, offset, rows):
        self.total = total
        self.loaded = dict(enumerate(rows, offset))
        self.viewport = ()

    def __len__(self):
        return self.total

    def __getitem__(self, index):
        if not 0 <= index < self.total:
            raise IndexError(index)
        return self.loaded.get(index) or {"title": ""}

    def window(self, visible):
        """Visible pages first, then one on either side. Never span a gap in GTK bindings."""
        offsets = list(dict.fromkeys(map(batch_start, visible)))
        before, after = offsets[0] - DEFAULT_BATCH_SIZE, offsets[-1] + DEFAULT_BATCH_SIZE
        if before >= 0:
            offsets.append(before)
        if after < self.total:
            offsets.append(after)
        self.viewport = offsets

    def missing(self):
        for offset in self.viewport:
            if any(i not in self.loaded for i in range(offset, min(offset + DEFAULT_BATCH_SIZE, self.total))):
                return offset
        return None
