from __future__ import annotations

import hashlib
import json
from typing import Any

from schoolsync.domain.models import ColumnSpec


def compute_schema_hash(columns: list[ColumnSpec]) -> str:
    """Deterministic SHA-256 fingerprint of a schema design (ignores AI confidence)."""
    canonical = sorted(
        (c.canonical_dict() for c in columns),
        key=lambda d: d["source_name"],
    )
    payload = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def classify_change(
    previous: list[ColumnSpec] | None,
    current: list[ColumnSpec],
) -> tuple[str | None, bool]:
    """Compare ``current`` against the latest saved version ``previous``.

    Returns ``(change_type, needs_review)``:
    - ``change_type`` is ``None`` when the design is identical to ``previous``.
    - Otherwise one of ``first_version``, ``column_added``, ``column_removed``,
      ``column_renamed``, ``type_widened``, ``other``.
    - ``needs_review`` is True when ``change_type == 'other'``, when a required
      (``can_be_empty=False``) column is removed, or when the set of ID columns
      changes (renaming an ID column preserves the ID).
    """
    if previous is None:
        return "first_version", False

    prev_map = {c.source_name: c.canonical_dict() for c in previous}
    curr_map = {c.source_name: c.canonical_dict() for c in current}

    if prev_map == curr_map:
        return None, False

    prev_names = set(prev_map)
    curr_names = set(curr_map)
    removed = prev_names - curr_names
    added = curr_names - prev_names
    common = prev_names & curr_names

    changed_common = [name for name in common if prev_map[name] != curr_map[name]]

    if not removed and added and not changed_common:
        change_type = "column_added"
    elif removed and not added and not changed_common:
        change_type = "column_removed"
    elif len(removed) == 1 and len(added) == 1 and not changed_common:
        old_col = prev_map[next(iter(removed))]
        new_col = curr_map[next(iter(added))]
        same_meaning_and_type = (
            old_col["meaning"] == new_col["meaning"]
            and old_col["type"] == new_col["type"]
        )
        other_fields_same = (
            old_col["format"] == new_col["format"]
            and old_col["can_be_empty"] == new_col["can_be_empty"]
            and old_col["part_of_id"] == new_col["part_of_id"]
            and old_col["empty_values"] == new_col["empty_values"]
        )
        change_type = "column_renamed" if (same_meaning_and_type and other_fields_same) else "other"
    elif not removed and not added and changed_common:
        all_widened = True
        for name in changed_common:
            old_col = prev_map[name]
            new_col = curr_map[name]
            if not (old_col["type"] == "integer" and new_col["type"] == "decimal"):
                all_widened = False
                break
            old_rest = {k: v for k, v in old_col.items() if k != "type"}
            new_rest = {k: v for k, v in new_col.items() if k != "type"}
            if old_rest != new_rest:
                all_widened = False
                break
        change_type = "type_widened" if all_widened else "other"
    else:
        change_type = "other"

    # Determine whether this schema change requires human review.
    if change_type == "other":
        return change_type, True

    if change_type == "column_renamed":
        # A pure rename preserves required columns and the ID set.
        return change_type, False

    removed_required = any(not prev_map[name]["can_be_empty"] for name in removed)
    prev_ids = {name for name, c in prev_map.items() if c["part_of_id"]}
    curr_ids = {name for name, c in curr_map.items() if c["part_of_id"]}
    id_changed = prev_ids != curr_ids

    needs_review = removed_required or id_changed
    return change_type, needs_review


def apply_column_overrides(
    base_columns: list[ColumnSpec],
    overrides: list[dict[str, Any]],
) -> list[ColumnSpec]:
    """Merge human approval overrides by ``source_name`` into ``base_columns``.

    Raises ``ValueError`` if an override references an unknown ``source_name``.
    """
    override_map: dict[str, dict[str, Any]] = {}
    for item in overrides:
        src = item["source_name"]
        if src in override_map:
            raise ValueError(f"Duplicate override for source_name '{src}'.")
        override_map[src] = item

    known = {c.source_name for c in base_columns}
    unknown = [src for src in override_map if src not in known]
    if unknown:
        raise ValueError(f"Override references unknown source_name(s): {', '.join(unknown)}.")

    merged: list[ColumnSpec] = []
    for col in base_columns:
        ov = override_map.get(col.source_name)
        if not ov:
            merged.append(col)
            continue
        data = col.to_dict()
        for key in ("meaning", "type", "format", "can_be_empty", "part_of_id", "empty_values"):
            if key in ov and ov[key] is not None:
                data[key] = ov[key]
        # Clear format if the column was changed away from date and no new format was given.
        if data["type"] != "date" and "format" not in ov:
            data.pop("format", None)
        merged.append(ColumnSpec.from_dict(data))
    return merged
