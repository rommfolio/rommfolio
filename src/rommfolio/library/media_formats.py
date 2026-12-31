"""Frontend choices and their planners. Config stores stable IDs, not menu positions."""
from collections.abc import Callable
from typing import NamedTuple

from ..romm.media import MEDIA_TYPES
from .media import ES_DE_TYPES, plan_all
from .media import plan_media as plan_es_de


class MediaFormat(NamedTuple):
    label: str
    plan: Callable | None
    types: frozenset[str] = frozenset()


MEDIA_FORMATS = {
    "none": MediaFormat("None", None),
    "es-de": MediaFormat("ES-DE", plan_es_de, ES_DE_TYPES),
    "all": MediaFormat("All", plan_all, MEDIA_TYPES),
}


def es_de(config):
    return config.get("frontend", "es-de") == "es-de"


def media_format(config):
    if es_de(config):
        return "es-de"
    return "all" if config.get("media_download_format") == "all" else "none"


def media_types(config):
    """An absent preference enables every type; an empty selection enables none."""
    selected = config.get("media_download_types")
    if not isinstance(selected, list):
        return MEDIA_TYPES
    return MEDIA_TYPES.intersection(kind for kind in selected if isinstance(kind, str))
