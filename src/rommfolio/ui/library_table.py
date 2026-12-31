"""Shared GTK table cells and bindings for the library browser."""
from .gtk import Gtk, Pango


class CoverTitle:
    def __init__(self, width, height, *, covers):
        self.placeholder = False
        self.widget = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.picture = None
        if covers:
            self.picture = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True)
            slot = Gtk.Box(width_request=width, height_request=height)
            icon = Gtk.Overlay(child=slot, valign=Gtk.Align.CENTER)
            icon.add_overlay(self.picture)
            self.widget.append(icon)
        labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER)
        self.title = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                               lines=2, ellipsize=Pango.EllipsizeMode.END)
        self.title.add_css_class("heading")
        self.subtitle = Gtk.Label(xalign=0, single_line_mode=True, ellipsize=Pango.EllipsizeMode.END)
        self.subtitle.add_css_class("dim-label")
        labels.append(self.title)
        if covers:
            labels.append(self.subtitle)
        else:
            details = Gtk.Box(spacing=6)
            details.append(self.subtitle)
            labels.append(details)
        # Size from a fixed line count at the current font scale, independently
        # of title wrapping, installation status and the offline notice.
        space = Gtk.Label(label="\n\n" if covers else "\n", width_chars=14, margin_top=3, margin_bottom=3)
        caption = Gtk.Overlay(child=space, hexpand=True)
        caption.add_overlay(labels)
        self.widget.append(caption)

    def bind(self, row):
        # A long seek often recycles an already empty cell for another unloaded position.
        placeholder = "id" not in row
        if placeholder and self.placeholder:
            return
        self.placeholder = placeholder
        self.title.set_text(row["title"])
        self.title.set_tooltip_text(row["title"])
        self.refresh(row)
        self.set_cover(row.get("cover"))

    def refresh(self, row):
        text = self.subtitle_text(row)
        self.subtitle.set_text(text)
        self.subtitle.set_visible(bool(text))

    def set_cover(self, texture):
        if self.picture is not None:
            self.picture.set_paintable(texture)


class LibraryTable:
    def __init__(self, activate, row_at, queue_artwork, sort_changed, *, name_cell, name_key):
        self.row_at = row_at
        self.queue_artwork = queue_artwork
        self.names = {}
        self.text_cells = {}
        self.columns = {}
        self.widget = Gtk.ColumnView(
            show_row_separators=True,
            show_column_separators=True,
            tab_behavior=Gtk.ListTabBehavior.ITEM,
        )
        self.widget.update_property([Gtk.AccessibleProperty.LABEL], ["Games"])
        self.widget.add_css_class("rommfolio-library-table")
        self.widget.connect("activate", lambda _, pos: activate(pos))
        name = Gtk.ColumnViewColumn(title="Title", factory=self.name_factory(name_cell), expand=True)
        self.add_column(name_key, name)
        self.sorter = self.widget.get_sorter()
        self.sort_handler = self.sorter.connect("changed", self.header_changed, sort_changed)

    def name_factory(self, name_cell):
        name_factory = Gtk.SignalListItemFactory()
        name_factory.connect("setup", self.setup_name, name_cell)
        name_factory.connect("bind", self.bind_name)
        name_factory.connect("unbind", self.unbind_name)
        return name_factory

    def add_column(self, key, column):
        # GTK owns the header and its arrow. Sort through the browser so the
        # model, selection and artwork all refer to the same ordered rows.
        column.set_sorter(Gtk.CustomSorter.new(lambda *_: Gtk.Ordering.EQUAL))
        self.columns[key] = column
        self.widget.append_column(column)

    def header_changed(self, sorter, _, sort_changed):
        primary = sorter.get_primary_sort_column()
        direction = sorter.get_primary_sort_order()
        for key, column in self.columns.items():
            if column == primary:
                sort_changed(key, direction == Gtk.SortType.DESCENDING)
                break

    def set_sort(self, key, descending):
        direction = Gtk.SortType.DESCENDING if descending else Gtk.SortType.ASCENDING
        with self.sorter.handler_block(self.sort_handler):
            self.widget.sort_by_column(self.columns[key], direction)

    def setup_name(self, _, item, name_cell):
        item.name_cell = name_cell()
        item.bound_position = None
        item.set_child(item.name_cell.widget)

    def bind_name(self, _, item):
        position = item.get_position()
        item.bound_position = position
        self.names[position] = item.name_cell
        item.name_cell.bind(self.row_at(position))
        self.queue_artwork()

    def unbind_name(self, _, item):
        position = item.bound_position
        if self.names.get(position) is item.name_cell:
            del self.names[position]
        item.bound_position = None
        if not item.name_cell.placeholder:
            item.name_cell.set_cover(None)

    def add_text_column(self, title, key, width):
        cells = self.text_cells[key] = {}

        def bind(_, item):
            position = item.get_position()
            item.bound_position = position
            cells[position] = item
            self.update_text(item, self.row_at(position), key)

        def unbind(_, item):
            position = item.bound_position
            if cells.get(position) is item:
                del cells[position]

        factory = Gtk.SignalListItemFactory()
        factory.connect("bind", bind)
        factory.connect("unbind", unbind)
        column = Gtk.ColumnViewColumn(title=title, factory=factory, fixed_width=width)
        self.add_column(key, column)

    def update_text(self, item, row, key):
        # Fixed-width metadata columns don't need a child until their page
        # arrives. Keep recycled labels, but clear both text and tooltip.
        label = item.get_child()
        if label is None:
            if "id" not in row:
                return
            label = Gtk.Label(xalign=0.5, single_line_mode=True, ellipsize=Pango.EllipsizeMode.END)
            item.set_child(label)
        value = self.cell_text(row, key)
        if value == label.get_text():
            return
        label.set_text(value)
        label.set_tooltip_text(value if value and value != "—" else None)

    def rebind(self, position):
        row = self.row_at(position)
        if (cell := self.names.get(position)) is not None:
            cell.bind(row)
        for key, cells in self.text_cells.items():
            if (item := cells.get(position)) is not None:
                self.update_text(item, row, key)

    def refresh(self, position):
        if (cell := self.names.get(position)) is not None:
            cell.refresh(self.row_at(position))

    def set_cover(self, position, texture):
        if (cell := self.names.get(position)) is not None:
            cell.set_cover(texture)
