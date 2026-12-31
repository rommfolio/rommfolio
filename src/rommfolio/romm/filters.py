"""RomM filter values and length bounds."""
import re
from typing import Final

CHOICE_FIELDS: Final = {
    "genres": "Genre",
    "developers": "Developer",
    "publishers": "Publisher",
    "regions": "Region",
    "languages": "Language",
}
STATUS_CHOICES: Final = {
    "backlogged": "Backlogged",
    "now_playing": "Now Playing",
    "incomplete": "Incomplete",
    "finished": "Finished",
    "completed_100": "Completed 100%",
    "retired": "Retired",
    "never_playing": "Never Playing",
}
LENGTH_BOUNDS: Final = {
    "hltb_main_story_min": "Min",
    "hltb_main_story_max": "Max",
}
SECONDS_PER_HOUR = 3600


def parse_filter_choices(data):
    if not isinstance(data, dict):
        raise ValueError("RomM did not return valid filter choices.")
    choices = {}
    for field in CHOICE_FIELDS:
        values = data.get(field)
        if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
            raise ValueError("RomM did not return valid filter choices.")
        choices[field] = sorted({value for value in values if value.strip()},
                                key=lambda value: (value.casefold(), value))
    return choices


def player_bounds(label):
    """A lone count is exact. Unknown or invalid ranges match no group size."""
    if not label:
        return None, None
    match = re.fullmatch(r"\s*([0-9]{1,19})(?:\s*[-–—]\s*([0-9]{1,19}))?\s*", label)
    if match:
        lower = int(match[1])
        upper = int(match[2]) if match[2] else lower
        if 0 < lower <= upper < 2**63:
            return lower, upper
    return None, None


def length_filter_params(from_hours, to_hours):
    bounds = []
    for text in (from_hours, to_hours):
        value = text.strip()
        if value and not value.isdecimal():
            raise ValueError("Enter whole, non-negative hours or leave the field blank.")
        hours = int(value) if value else None
        if hours is not None and hours * SECONDS_PER_HOUR >= 2**63:
            raise ValueError("The number of hours is too large.")
        bounds.append(hours)
    lower, upper = bounds
    if lower is not None and upper is not None and lower > upper:
        raise ValueError("Minimum hours cannot exceed maximum hours.")
    return {key: value * SECONDS_PER_HOUR for key, value in zip(LENGTH_BOUNDS, bounds, strict=True)
            if value is not None}
