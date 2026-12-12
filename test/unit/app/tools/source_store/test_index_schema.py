"""Keep persisted tool indexes readable across ``ToolIndex`` model changes.

Galaxy servers load tool source store bundles built by another Galaxy of the
same ``INDEX_SCHEMA_REVISION``, older or newer. These tests compare the model
with the snapshot of its revision's schemas (as read and as written), without
the prose and defaults that do not change what a reader accepts.

The shape of the dict-typed fields (``panel_views``, ``xrefs``,
``requirements``, ``container_requirements``) is not in the schema, but is
part of the same contract.
"""

import json
from pathlib import Path
from typing import Any

from pydantic.json_schema import JsonSchemaMode

from galaxy.tools.source_store.index import (
    INDEX_CAPABILITIES,
    INDEX_SCHEMA_HASH,
    INDEX_SCHEMA_REVISION,
    ToolIndex,
)

SNAPSHOT = Path(__file__).parent / f"tool_index_schema_revision_{INDEX_SCHEMA_REVISION}.json"

# Fields added to the model since the snapshot, each with the capability in
# INDEX_CAPABILITIES that marks the indexes holding its data, or None when a
# reader can use the field's default for an index built without it.
NEW_FIELD_CAPABILITIES: dict[str, str | None] = {}

ANNOTATIONS = {"title", "description", "default", "examples"}
MODES: tuple[JsonSchemaMode, ...] = ("validation", "serialization")


def _structure(schema: Any) -> Any:
    if isinstance(schema, list):
        return [_structure(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    structure = {}
    for key, value in schema.items():
        if key in ANNOTATIONS:
            continue
        if key in ("properties", "$defs"):
            structure[key] = {name: _structure(sub) for name, sub in value.items()}
        else:
            structure[key] = _structure(value)
    return structure


def _models(schema: dict[str, Any]) -> dict[str, dict[str, Any]]:
    root = {key: value for key, value in schema.items() if key != "$defs"}
    return {"ToolIndex": root, **schema.get("$defs", {})}


def _current() -> dict[str, Any]:
    return {mode: _structure(ToolIndex.model_json_schema(mode=mode)) for mode in MODES}


def _snapshot() -> dict[str, Any]:
    return json.loads(SNAPSHOT.read_text())


def _readability_errors(mode: str, old_schema: dict[str, Any], new_schema: dict[str, Any]) -> list[str]:
    errors = []
    current = _models(new_schema)
    for model, old in _models(old_schema).items():
        new = current.get(model)
        if new is None:
            errors.append(f"{mode}: {model} removed")
            continue
        # Everything but the fields: an enum's values, additionalProperties, the type.
        for key in sorted((set(old) | set(new)) - {"properties", "required"}):
            if old.get(key) != new.get(key):
                errors.append(f"{mode}: {model} {key} changed from {old.get(key)} to {new.get(key)}")
        for field, old_field in old.get("properties", {}).items():
            new_field = new.get("properties", {}).get(field)
            if new_field is None:
                errors.append(f"{mode}: {model}.{field} removed")
            elif new_field != old_field:
                errors.append(f"{mode}: {model}.{field} changed from {old_field} to {new_field}")
        if mode == "validation":
            for field in sorted(set(new.get("required", ())) - set(old.get("required", ()))):
                errors.append(f"{mode}: {model}.{field} is required")
    return errors


def test_index_model_reads_and_writes_indexes_of_its_revision():
    snapshot, current = _snapshot(), _current()
    errors = [error for mode in MODES for error in _readability_errors(mode, snapshot[mode], current[mode])]
    assert not errors, (
        f"Galaxy servers would misread indexes of revision {INDEX_SCHEMA_REVISION}: {errors}. Make the change "
        "additive, or bump INDEX_SCHEMA_REVISION in galaxy/tools/source_store/index.py and snapshot the new "
        f"revision's schemas by running this file. Only a renamed model class with the same fields may update "
        f"{SNAPSHOT.name} instead."
    )


def test_new_index_fields_name_a_capability():
    snapshot = _models(_snapshot()["validation"])
    added = {
        f"{model}.{field}"
        for model, schema in _models(_current()["validation"]).items()
        for field in schema.get("properties", {})
        if field not in snapshot.get(model, {}).get("properties", {})
    }
    unlisted = sorted(added - NEW_FIELD_CAPABILITIES.keys())
    assert not unlisted, (
        f"List {unlisted} in NEW_FIELD_CAPABILITIES. An index built before the field existed holds its default: "
        "if readers rely on the field's data, add a capability to INDEX_CAPABILITIES and map the field to it."
    )
    unknown = {cap for cap in NEW_FIELD_CAPABILITIES.values() if cap is not None} - set(INDEX_CAPABILITIES)
    assert not unknown, f"Add {sorted(unknown)} to INDEX_CAPABILITIES"


def test_index_schema_hash_is_pinned():
    # Published bundles are not matched on this hash, but a change to it is a
    # change to the index model; decide what it means before updating the pin.
    assert INDEX_SCHEMA_HASH == "c90ca5455dfe48a0179a2e1ea5ae7fe8", (
        f"The ToolIndex model changed (schema hash {INDEX_SCHEMA_HASH}). If only descriptions changed, update the "
        "pin. If the populator now fills a field differently, or readers rely on a new field, also add a capability "
        "to INDEX_CAPABILITIES, so indexes built by earlier code are re-parsed instead of served. "
        "test_index_model_reads_and_writes_indexes_of_its_revision decides whether INDEX_SCHEMA_REVISION must change."
    )


def write_snapshot() -> None:
    SNAPSHOT.write_text(json.dumps(_current(), indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    # After bumping INDEX_SCHEMA_REVISION:
    #   PYTHONPATH=lib python test/unit/app/tools/source_store/test_index_schema.py
    write_snapshot()
