"""Letter ranges and their query-scoped cache for RomM title browsing."""
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from itertools import pairwise
from string import ascii_uppercase
from types import MappingProxyType
from unicodedata import normalize

LETTERS = ("#", *ascii_uppercase, "*")


def browsing_revision(client):
    if client is None:
        return None, None
    return client.catalogue_revision, client.visibility_revision


def _letter_ranges(index, total):
    """Convert first-letter offsets into spans, merging non-letter buckets."""
    offsets = sorted((offset, label) for label, offset in index.items() if 0 <= offset < total)
    if offsets and offsets[0][0]:
        offsets.insert(0, (0, "*"))
    ranges = {}
    offsets.append((total, ""))
    for (start, label), (end, _) in pairwise(offsets):
        initial = normalize("NFD", label.upper())[:1]
        if initial in LETTERS[1:-1]:
            letter = initial
        else:
            letter = "#" if initial.isdecimal() or initial == "#" else "*"
        ranges.setdefault(letter, []).append((start, end - start))
    return MappingProxyType({letter: tuple(spans) for letter, spans in ranges.items()})


@dataclass(frozen=True)
class LetterIndex:
    """Single-query cache entry, immutable so workers can share a snapshot."""

    _key: tuple | None = None
    total: int | None = None
    ranges: Mapping[str, tuple[tuple[int, int], ...]] = field(
        default_factory=lambda: MappingProxyType({}))

    def for_query(self, client, platform_id, descending, filters, search="", installed_ids=None):
        key = (browsing_revision(client), platform_id, descending, frozenset(filters.items()), search, installed_ids)
        return self if self._key == key else LetterIndex(key)

    def with_offsets(self, total, offsets):
        total = total or 0
        return replace(self, total=total, ranges=_letter_ranges(offsets or {}, total))

    @property
    def letters(self):
        return tuple(letter for letter in LETTERS if letter in self.ranges)

    def letter_at(self, offset):
        starts = ((start, letter) for letter, spans in self.ranges.items() for start, _ in spans)
        return max((pair for pair in starts if pair[0] <= offset), default=(0, None))[1]

    def start(self, letter):
        spans = self.ranges.get(letter)
        return spans[0][0] if spans else None
