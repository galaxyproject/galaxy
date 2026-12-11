"""Write tool patch collections for tests."""

from pathlib import Path
from typing import (
    Any,
    Dict,
    List,
    Optional,
)

import yaml

UPSTREAM = {"repo": "owner1/tools", "pr": 1, "merge_commit": "0123456789abcdef0123456789abcdef01234567"}


def write_collection(
    root: Path,
    files: Dict[str, Any],
    *,
    name: str = "test-patches",
    format_version: int = 1,
    codes: Optional[Dict[str, Any]] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    metadata = {"name": name, "version": "2026.11.25", "format_version": format_version, **(extra or {})}
    (root / "collection.yml").write_text(yaml.safe_dump(metadata))
    for rel, doc in files.items():
        path = root / "patches" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(doc if isinstance(doc, str) else yaml.safe_dump(doc))
    if codes is not None:
        (root / "codes.yml").write_text(yaml.safe_dump({"format_version": 1, "codes": codes}))
    return root


def security_patch(ops: List[Dict[str, Any]], reproducibility: str, doc: str, **extra: Any) -> Dict[str, Any]:
    """A ``kind: security`` patch file document."""
    return {
        "format_version": 1,
        "kind": "security",
        "upstream": [UPSTREAM],
        "reproducibility": reproducibility,
        "reproducibility_doc": doc,
        "ops": ops,
        **extra,
    }


def replace_text_op(path: str, old: str, new: str, occurrences: int = 1) -> Dict[str, Any]:
    return {"replace_text": {"path": path, "old": old, "new": new, "occurrences": occurrences}}
