"""Shared GTK styling and accessible control presentation."""
from .gtk import Gtk

FOCUS_CSS = """
.filter-dot {
    min-width: 7px;
    min-height: 7px;
    border-radius: 50%;
    background-color: var(--accent-color);
}

dialog.shortcuts headerbar {
    padding-top: 6px;
}

dialog.shortcuts preferencespage clamp > box {
    margin-top: 12px;
}

button.header-action, menubutton.header-action > button {
    padding: 0 6px 0 3px;
    font-weight: normal;
}

/* Contrast behind the transparent cutouts and white rim of Kenney's buttons. */
.controller-prompt {
    background-image: radial-gradient(circle, #242424 11px, transparent 12px);
}

.rommfolio-catalogue-notice {
    background-color: color-mix(in srgb, var(--warning-bg-color) 22%, transparent);
    border-radius: 6px;
    padding: 3px 6px;
}

.rommfolio-screenshot-strip {
    padding: 10px 12px;
    border-radius: 8px;
    background-color: color-mix(in srgb, currentColor 8%, transparent);
}

.rommfolio-screenshot-tile {
    padding: 0;
}

.rommfolio-screenshot-viewer {
    background-color: black;
}

.rommfolio-transfer-downloaded {
    --transfer-tint: color-mix(in srgb, var(--success-bg-color) 13%, transparent);
}

.rommfolio-transfer-removed {
    --transfer-tint: color-mix(in srgb, var(--error-bg-color) 13%, transparent);
}

.rommfolio-transfer-failed {
    --transfer-tint: color-mix(in srgb, var(--warning-bg-color) 18%, transparent);
}

.rommfolio-transfer-failed,
.rommfolio-transfer-downloaded,
.rommfolio-transfer-removed {
    background-image: linear-gradient(var(--transfer-tint), var(--transfer-tint));
}

.rommfolio-downloads,
.rommfolio-downloads > row {
    border-radius: 0;
}

.rommfolio-downloads button.circular {
    background-color: color-mix(in srgb, var(--window-fg-color) 8%, var(--view-bg-color));
}

.rommfolio-downloads button.circular:hover {
    background-color: color-mix(in srgb, var(--window-fg-color) 16%, var(--view-bg-color));
}

.rommfolio-downloads button.circular:active {
    background-color: color-mix(in srgb, var(--window-fg-color) 24%, var(--view-bg-color));
}

.rommfolio-downloads > row:selected {
    background-color: transparent;
    box-shadow: inset 0 0 0 2px var(--accent-color);
}

.rommfolio-grid > child {
    margin: 1px;
    padding: 6px;
    border-radius: 10px;
}

.rommfolio-grid > child:hover {
    background-color: color-mix(in srgb, currentColor 7%, transparent);
}

.rommfolio-grid > child:selected {
    background-color: color-mix(in srgb, var(--accent-bg-color) 24%, transparent);
    box-shadow: none;
    outline: 2px solid var(--accent-color);
    outline-offset: -2px;
}

.rommfolio-grid .caption {
    opacity: 0.75;
}

.rommfolio-cover {
    border-radius: 5px;
    box-shadow: 0 1px 4px rgb(0 0 0 / 22%);
}

.rommfolio-cover-slot {
    border-radius: 10px;
    background-color: color-mix(in srgb, currentColor 6%, transparent);
}

.rommfolio-missing-cover {
    -gtk-icon-filter: opacity(50%);
}

.rommfolio-grid .rommfolio-catalogue-notice {
    background-color: var(--warning-bg-color);
    color: var(--warning-fg-color);
}

.rommfolio-game-list > listview > row:selected {
    background-color: color-mix(in srgb, var(--accent-bg-color) 24%, transparent);
    box-shadow: inset 0 0 0 2px var(--accent-color);
}

.rommfolio-grid > child:focus-visible,
.rommfolio-game-list > listview > row:focus-visible {
    outline: 2px solid currentColor;
    outline-offset: -5px;
}

/* A border would make the header wider than the sum of the columns.
   Selected rows already have a trailing edge from the selection outline. */
.rommfolio-game-list:dir(ltr) > header,
.rommfolio-game-list:dir(ltr) > listview > row:not(:selected) {
    box-shadow: inset -1px 0 var(--border-color);
}

.rommfolio-game-list:dir(rtl) > header,
.rommfolio-game-list:dir(rtl) > listview > row:not(:selected) {
    box-shadow: inset 1px 0 var(--border-color);
}

.rommfolio-game-list > listview > row:last-child {
    border-bottom: 1px solid var(--border-color);
}

.rommfolio-library-table row > cell {
    padding: 5px 8px;
}

/* Adwaita shrinks and dims the inner box, not the header button. */
.rommfolio-library-table > header > button > box {
    color: var(--window-fg-color);
    font-size: 1em;
    font-weight: bold;
}

.rommfolio-library-table > header sort-indicator.unsorted {
    opacity: 0;
}

.rommfolio-keyboard-key {
    min-width: 20px;
    padding-left: 3px;
    padding-right: 3px;
}

.rommfolio-letter-button {
    min-width: 20px;
    min-height: 20px;
    padding: 3px 6px;
}

.rommfolio-letter-button:focus-visible {
    outline: none;
}

.rommfolio-letter-button:focus-visible > label {
    border-radius: 50%;
    outline: 2px solid var(--accent-color);
}

.rommfolio-letter-button.suggested-action:focus-visible > label {
    outline-color: var(--window-fg-color);
    outline-offset: 1px;
}

.rommfolio-letter-button.suggested-action {
    background: transparent;
    box-shadow: none;
}

.rommfolio-letter-button.suggested-action > label {
    background-color: var(--accent-bg-color);
    border-radius: 50%;
}

.rommfolio-letter-button.suggested-action:hover > label {
    background-color: color-mix(in srgb, var(--accent-bg-color) 88%, var(--accent-fg-color));
}

.rommfolio-letter-button.suggested-action:active > label {
    background-color: color-mix(in srgb, var(--accent-bg-color) 80%, black);
}

.rommfolio-settings-option {
    padding: 6px 10px;
}

.rommfolio-platform-hidden {
    opacity: 0.65;
}

.rommfolio-platform-hidden:focus-within {
    opacity: 1;
}

.rommfolio-downloaded-badge {
    background-color: var(--success-bg-color);
    color: var(--success-fg-color);
    border: 1px solid currentColor;
    border-radius: 12px;
    min-width: 20px;
    min-height: 20px;
    font-weight: bold;
}

.rommfolio-library-table .rommfolio-downloaded-badge {
    min-width: 14px;
    min-height: 14px;
}

@media (prefers-contrast: more) {
    .rommfolio-platform-hidden,
    .rommfolio-grid .caption {
        opacity: 1;
    }

    .rommfolio-missing-cover {
        -gtk-icon-filter: none;
    }

    .rommfolio-catalogue-notice,
    .rommfolio-cover-slot {
        box-shadow: inset 0 0 0 1px currentColor;
    }

    .rommfolio-downloads > row:focus-visible,
    .rommfolio-grid > child:focus-visible,
    .rommfolio-game-list > listview > row:focus-visible {
        outline: 3px solid currentColor;
        outline-offset: -5px;
    }
}
"""


def name_control(control, name):
    # GTK gives mnemonic labels and Adw.ActionRow titles precedence over LABEL.
    control.reset_relation(Gtk.AccessibleRelation.LABELLED_BY)
    control.update_property([Gtk.AccessibleProperty.LABEL], [name])


def set_field_error(entry, error):
    if error:
        entry.update_state([Gtk.AccessibleState.INVALID], [int(Gtk.AccessibleInvalidState.TRUE)])
        entry.update_property([Gtk.AccessibleProperty.DESCRIPTION], [error])
        entry.add_css_class("error")
    else:
        entry.reset_state(Gtk.AccessibleState.INVALID)
        entry.reset_property(Gtk.AccessibleProperty.DESCRIPTION)
        entry.remove_css_class("error")


def icon_button(icon, label, **kwargs):
    button = Gtk.Button(icon_name=icon, tooltip_text=label, **kwargs)
    button.update_property([Gtk.AccessibleProperty.LABEL], [label])
    return button


def install_focus_styles(display):
    provider = Gtk.CssProvider()
    provider.load_from_string(FOCUS_CSS)
    Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
