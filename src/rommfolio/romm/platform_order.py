"""Sort and group the platform records returned by RomM."""
from collections import defaultdict

GROUP_MODES = {
    "flat": "None",
    "family": "Family",
    "category": "Category",
    "generation": "Generation",
}


def section_for(row, mode):
    if mode == "family":
        name = row.get("family_name")
        if not name:
            return None, "Other"
        return (name.casefold(), row.get("family_slug") or name.casefold()), name
    if mode == "category":
        category = row.get("category")
        if not category:
            return None, "Other"
        return category.casefold(), category.replace("_", " ").title()
    generation = row.get("generation")
    if type(generation) is int and generation > 0:
        return generation, f"Generation {generation}"
    return None, "Unknown Generation"


def order_platforms(rows, mode, descending):
    ordered = sorted(rows, key=lambda row: row["title"].casefold(), reverse=descending)
    if mode == "flat":
        return ordered
    groups = defaultdict(list)
    for row in ordered:
        key, label = section_for(row, mode)
        groups[key].append(dict(row, section=label))
    keys = sorted((key for key in groups if key is not None), reverse=descending)
    return [row for key in keys for row in groups[key]] + groups[None]
