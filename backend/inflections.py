"""
Convert flat `forms` rows from SQLite into structured inflection tables.
"""
from __future__ import annotations
import json

_META_NOISE = {"table-tags", "inflection-template", "class"}
_EMPTY_FORMS = {"-", "—", ""}


def _parse_tags(tags_json: str | None) -> list[str]:
    if not tags_json:
        return []
    try:
        v = json.loads(tags_json)
        return v if isinstance(v, list) else []
    except (json.JSONDecodeError, TypeError):
        return []


def build_inflections(forms: list[dict]) -> dict:
    """
    Args:
        forms: list of row dicts from the `forms` table with keys:
               form, roman, source, kind, tags_json, links_json

    Returns a dict with keys:
        declension: {class_tags, rows} or None
        conjugation: {class_tags, rows} or None
        related_forms: [{form, tags}, ...]
    """
    decl_meta_tags: list[list[str]] = []
    decl_rows: list[dict] = []
    conj_meta_tags: list[list[str]] = []
    conj_rows: list[dict] = []
    related: list[dict] = []

    for f in forms:
        kind: str = f.get("kind") or ""
        source: str = f.get("source") or ""
        form: str = f.get("form") or ""
        tags = _parse_tags(f.get("tags_json"))

        if kind == "romanization":
            continue

        if kind == "table_meta":
            class_info = [t for t in tags if t not in _META_NOISE]
            if source == "declension":
                decl_meta_tags.append(class_info)
            elif source == "conjugation":
                conj_meta_tags.append(class_info)

        elif kind == "inflected":
            row = {"form": form, "tags": tags}
            if source == "declension":
                decl_rows.append(row)
            elif source == "conjugation":
                conj_rows.append(row)

        elif kind == "other":
            if "canonical" in tags:
                continue
            if form and form not in _EMPTY_FORMS:
                related.append({"form": form, "tags": tags})

    def _flatten_class(meta_list: list[list[str]]) -> list[str]:
        seen: set[str] = set()
        result: list[str] = []
        for tag_group in meta_list:
            for t in tag_group:
                if t and t not in seen:
                    seen.add(t)
                    result.append(t)
        return result

    return {
        "declension": {
            "class_tags": _flatten_class(decl_meta_tags),
            "rows": decl_rows,
        } if decl_rows else None,
        "conjugation": {
            "class_tags": _flatten_class(conj_meta_tags),
            "rows": conj_rows,
        } if conj_rows else None,
        "related_forms": related,
    }
