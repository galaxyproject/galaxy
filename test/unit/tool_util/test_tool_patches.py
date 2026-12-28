"""Tests for galaxy.tool_util.patches."""

import copy
import hashlib
import itertools
import logging
import os
import re
import shutil
import struct
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from types import UnionType
from typing import (
    Any,
    get_args,
    get_origin,
    Union,
)

import pytest
import yaml
from Cheetah.Template import Template
from lxml import etree
from pydantic import (
    BaseModel,
    TypeAdapter,
    ValidationError,
)

from galaxy.tool_util.parser import get_tool_source
from galaxy.tool_util.parser.interface import ToolSource
from galaxy.tool_util.parser.xml import XmlToolSource
from galaxy.tool_util.patches import (
    checks as patch_checks,
    codes as patch_codes,
    collection as patch_collection,
    CollectionError,
    database as patch_database,
    engine as patch_engine,
    load_tool_patch_database,
    model as patch_model,
    patches_as_dicts,
    PatchState,
    ToolPatchCollectionsSummary,
    ToolPatchDatabase,
    ToolPatchInfo,
    UnreadableToolPatchError,
    UpstreamInfo,
    xmlutil as patch_xmlutil,
)
from galaxy.tool_util.patches.checks import (
    check_passes,
    failed_checks,
    is_negated,
)
from galaxy.tool_util.patches.engine import (
    ALREADY_APPLIED,
    APPLIED,
    evaluate_unit,
    MISMATCH,
    UnitResult,
)
from galaxy.tool_util.patches.hg import read_working_parent
from galaxy.tool_util.patches.keys import (
    is_valid_segment,
    key_from_ids,
    patch_key,
)
from galaxy.tool_util.patches.model import (
    AbsentCheck,
    CodesFile,
    FormatModel,
    NULL_MESSAGE,
    NULL_REQUIRED_MESSAGE,
    op_touches_dependencies,
    PatchCheck,
    PatchFile,
    PatchOp,
    PresentCheck,
    ScriptGuard,
    standalone_checks,
    UpstreamRef,
)
from galaxy.tool_util.patches.xmlutil import (
    find,
    fragment_has_doctype,
    fragment_has_entity_reference,
    invalid_selector_attributes,
    invalid_selector_tags,
    parse_fragment,
    selector_attributes,
    selector_has_brace_outside_quotes,
    selector_has_whitespace_outside_quotes,
    selector_is_valid,
    selector_outside_quotes,
    selector_reaches_dependencies,
    selector_tags,
    selector_uses_not_equal,
    selects_root,
)
from galaxy.tool_util.unittest_utils import functional_test_tool_path
from galaxy.tool_util.unittest_utils.tool_patches import (
    UPSTREAM,
    write_collection,
)
from galaxy.util import galaxy_directory
from galaxy.util.template import fill_template

GALAXY_CHANGE = [{"repo": "galaxyproject/galaxy", "pr": 2}]
DOC = "Jobs whose label contained a space now run with it quoted."

PROBE_TOOL = """<tool id="patch_probe" name="Patch Probe" version="1.0+galaxy0" profile="23.0">
    <command><![CDATA[
cat '$input1' > '$output1' &&
echo $label >> '$output1'
    ]]></command>
    <inputs>
        <param name="input1" type="data" format="txt"/>
        <param name="label" type="text" value="x">
            <sanitizer>
                <valid initial="string.ascii_letters"/>
            </sanitizer>
        </param>
        <param name="a" type="integer" value="1"/>
        <param name="b" type="integer" value="2"/>
        <param name="c" type="integer" value="3"/>
    </inputs>
    <outputs>
        <data name="output1" format="txt"/>
    </outputs>
    <help>Old help.</help>
</tool>
"""


def text_op(old: str, new: str, path: str = "command", occurrences: Any = 1, **meta: Any) -> dict[str, Any]:
    return {"replace_text": {"path": path, "old": old, "new": new, "occurrences": occurrences}, **meta}


QUOTE_LABEL = text_op("echo $label >>", "echo '$label' >>")


def security_doc(*ops: dict[str, Any], **fields: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "format_version": 1,
        "kind": "security",
        "upstream": [UPSTREAM],
        "reproducibility": "unusual_inputs",
        "reproducibility_doc": DOC,
        "ops": list(ops),
    }
    doc.update(fields)
    return {k: v for k, v in doc.items() if v is not None}


def compat_doc(*ops: dict[str, Any], **fields: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "format_version": 1,
        "kind": "compat",
        "needed_from": "26.1",
        "galaxy_change": GALAXY_CHANGE,
        "upstream": [],
        "reproducibility": "identical",
        "reproducibility_reason": "restores what older Galaxy releases did",
        "reproducibility_doc": "No job behaves differently.",
        "ops": list(ops),
    }
    doc.update(fields)
    return {k: v for k, v in doc.items() if v is not None}


ADVISORY = {"fixed_in": "1.0+galaxy1", "vulnerable": True, "action": "upgrade", "code": "context_drift", "reason": "r"}


PY2_TOOL = PROBE_TOOL.replace('profile="23.0"', 'profile="16.01"').replace(
    "echo $label >> '$output1'", "echo $label >> '$output1'\n#if $a <> 1\necho a >> '$output1'\n#end if"
)
NE_OP = text_op("#if $a <> 1", "#if $a != 1")
PY2TO3_DOC = "Python 2 Cheetah code is written as Python 3; every job renders the same command."


def python2to3_doc(*ops: dict[str, Any], **fields: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "format_version": 1,
        "kind": "python2to3",
        "upstream": [],
        "reproducibility": "identical",
        "reproducibility_doc": PY2TO3_DOC,
        "ops": list(ops),
    }
    doc.update(fields)
    return {k: v for k, v in doc.items() if v is not None}


def mixed_python2to3_doc(*ops: dict[str, Any], **fields: Any) -> dict[str, Any]:
    """Security ops (QUOTE_LABEL unless given) plus python2to3 ops, as a mixed file."""
    return security_doc(
        *ops,
        kind="mixed",
        upstream=[{**UPSTREAM, "kind": "security"}],
        **fields,
    )


def write_tool(path: Path, content: str = PROBE_TOOL) -> XmlToolSource:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    tool_source = get_tool_source(config_file=str(path))
    assert isinstance(tool_source, XmlToolSource)
    return tool_source


def command_text(command: str | None) -> str:
    assert command is not None
    return command


def run(tool_source: XmlToolSource, *ops: dict[str, Any]) -> UnitResult:
    return evaluate_unit(tool_source.xml_tree, [PatchOp.model_validate(op).body for op in ops])


@pytest.fixture
def probe(tmp_path: Path) -> XmlToolSource:
    return write_tool(tmp_path / "tools" / "probe.xml")


# --- model / load-time lint ---

# The collection's own metadata, which Galaxy accepts and ignores.
UPSTREAM_PROVENANCE: dict[str, Any] = {
    "merge_state": "mismatch",
    "subset": True,
    "dropped": "the test changes",
    "variant": "quotes the label instead of validating it",
}
UPSTREAM_PROVENANCE_CASES: dict[str, dict[str, Any]] = {
    "merge_state_applied": {"merge_state": "applied"},
    "merge_state_mismatch": {"merge_state": "mismatch"},
    "dropped": {"dropped": "the test changes"},
    "variant": {"variant": "quotes the label instead"},
    # the collection's lint asks for dropped or variant with subset; Galaxy doesn't
    "subset_alone": {"subset": True},
    "subset_with_dropped_and_variant": {k: v for k, v in UPSTREAM_PROVENANCE.items() if k != "merge_state"},
    "all_provenance_fields": UPSTREAM_PROVENANCE,
}
PROVENANCE = {"authored_against": {"repo": "owner1/tools", "commit": "0123456"}, "notes": ["first", {"nested": [1]}]}


@pytest.mark.parametrize(
    "doc",
    [
        pytest.param(security_doc({"set_attribute": {"path": "command", "name": "x", "value": "y"}}), id="unknown_op"),
        pytest.param(security_doc(QUOTE_LABEL, {"kind": "security"}), id="op_without_op_type"),
        pytest.param(
            security_doc(
                {**QUOTE_LABEL, "replace_element": {"path": "x", "old": "<x/>", "new": "<y/>", "occurrences": 1}}
            ),
            id="two_op_types",
        ),
        *[
            pytest.param(security_doc(text_op("a", "b", path=f"./@{attr}")), id=f"root_{attr}")
            for attr in ("id", "version", "profile", "tool_type")
        ],
        pytest.param(
            security_doc({"replace_element": {"path": ".", "old": "<tool/>", "new": "<tool/>", "occurrences": 1}}),
            id="replace_root",
        ),
        pytest.param(
            security_doc({"remove_element": {"path": ".", "old": "<tool/>", "occurrences": 1}}), id="remove_root"
        ),
        pytest.param(
            security_doc({"replace_element": {"path": "help", "old": "<help/>", "new": "<tool/>", "occurrences": 1}}),
            id="tool_fragment",
        ),
        *[
            pytest.param(security_doc(text_op("a", "b", occurrences=v)), id=f"occurrences_{v!r}")
            for v in (True, 1.0, "1", 0)
        ],
        pytest.param(security_doc(text_op("a", "a")), id="old_equals_new"),
        pytest.param(security_doc(text_op("", "b")), id="empty_old"),
        pytest.param(security_doc(text_op("a", "")), id="empty_new_text"),
        pytest.param(security_doc(text_op("a", "b", path="command[")), id="bad_selector"),
        pytest.param(
            security_doc({"add_element": {"parent": ".", "new": "<stdio/>", "position": "middle", "occurrences": 1}}),
            id="bad_position",
        ),
        pytest.param(
            security_doc({"replace_element": {"path": "help", "old": "<help>", "new": "<help/>", "occurrences": 1}}),
            id="bad_fragment",
        ),
        pytest.param(security_doc(QUOTE_LABEL, reproducibility_doc=None), id="missing_doc"),
        pytest.param(security_doc(QUOTE_LABEL, reproducibility_doc="  "), id="blank_doc"),
        pytest.param(compat_doc(QUOTE_LABEL, reproducibility_doc=None), id="missing_doc_at_identical"),
        pytest.param(security_doc(QUOTE_LABEL, reproducibility=None), id="missing_level"),
        pytest.param(
            security_doc(
                {
                    "replace_element": {
                        "path": "requirements/requirement",
                        "old": '<requirement type="package">a</requirement>',
                        "new": '<requirement type="package" version="2">a</requirement>',
                        "occurrences": 1,
                    }
                },
                reproducibility="ordinary_inputs",
            ),
            id="dependencies_op_without_flag",
        ),
        pytest.param(security_doc(QUOTE_LABEL, changes_dependencies=True), id="flag_without_dependencies_op"),
        pytest.param({k: v for k, v in security_doc(QUOTE_LABEL).items() if k != "kind"}, id="missing_kind"),
        pytest.param(security_doc(QUOTE_LABEL, kind="other"), id="unknown_kind"),
        pytest.param(security_doc(QUOTE_LABEL, format_version=2), id="format_version"),
        pytest.param(security_doc({**QUOTE_LABEL, "kind": "compat"}), id="op_kind_differs_from_file"),
        pytest.param(
            security_doc(
                {**QUOTE_LABEL, "kind": "security"}, kind="mixed", upstream=[{**UPSTREAM, "kind": "security"}]
            ),
            id="mixed_without_compat",
        ),
        pytest.param(
            security_doc(
                QUOTE_LABEL,
                {**text_op("cat", "cat -"), "kind": "compat", "needed_from": "26.1"},
                kind="mixed",
                galaxy_change=GALAXY_CHANGE,
                upstream=[{**UPSTREAM, "kind": "security"}],
            ),
            id="mixed_op_without_kind",
        ),
        pytest.param(compat_doc(QUOTE_LABEL, needed_from=None), id="compat_op_without_needed_from"),
        pytest.param(compat_doc(QUOTE_LABEL, reproducibility="unusual_inputs"), id="compat_not_identical"),
        pytest.param(security_doc({**QUOTE_LABEL, "needed_from": "26.1"}), id="security_op_needed_from"),
        pytest.param(security_doc(QUOTE_LABEL, needed_from="26.1"), id="security_file_needed_from"),
        pytest.param(compat_doc(QUOTE_LABEL, needed_from=26.1), id="needed_from_float"),
        pytest.param(compat_doc(QUOTE_LABEL, needed_from="26.1.2"), id="needed_from_point_release"),
        pytest.param(security_doc(ops=None), id="neither_ops_nor_advisory"),
        pytest.param(security_doc(ops=[]), id="empty_ops"),
        pytest.param(
            security_doc(ops=None, reproducibility=None, reproducibility_doc=None, advisory=ADVISORY, fixes=[]),
            id="advisory_only_with_ops_field",
        ),
        pytest.param(
            security_doc(
                ops=None,
                reproducibility=None,
                reproducibility_doc=None,
                advisory=ADVISORY,
                changes_dependencies=False,
            ),
            id="advisory_only_with_explicit_false_flag",
        ),
        pytest.param(
            security_doc(
                ops=None,
                reproducibility=None,
                reproducibility_doc=None,
                upstream=[],
                advisory={**ADVISORY, "fixed_in": ""},
            ),
            id="advisory_without_upstream_empty_fixed_in",
        ),
        pytest.param(python2to3_doc(NE_OP, reproducibility="unusual_inputs"), id="python2to3_not_identical"),
        pytest.param(python2to3_doc({**NE_OP, "needed_from": "26.1"}), id="python2to3_op_needed_from"),
        pytest.param(python2to3_doc(NE_OP, needed_from="26.1"), id="python2to3_file_needed_from"),
        pytest.param(python2to3_doc(text_op("Old help.", "New help.", path="help")), id="python2to3_help_text"),
        pytest.param(python2to3_doc(text_op("a", "b", path=".//command")), id="python2to3_loose_selector"),
        pytest.param(python2to3_doc(text_op("a", "b", path="command\n")), id="python2to3_path_with_newline"),
        pytest.param(
            python2to3_doc(text_op("a", "b", path="configfiles/configfile")), id="python2to3_unnamed_configfile"
        ),
        pytest.param(
            python2to3_doc(
                {
                    "replace_element": {
                        "path": "command",
                        "old": "<command/>",
                        "new": "<command>x</command>",
                        "occurrences": 1,
                    }
                }
            ),
            id="python2to3_element_op",
        ),
        pytest.param(python2to3_doc({**NE_OP, "kind": "python2to3"}, kind="mixed"), id="mixed_with_python2to3_only"),
        pytest.param(
            mixed_python2to3_doc({**QUOTE_LABEL, "kind": "security"}, NE_OP), id="mixed_python2to3_op_without_kind"
        ),
        pytest.param(
            compat_doc(
                {**QUOTE_LABEL, "kind": "compat"},
                {**NE_OP, "kind": "python2to3"},
                kind="mixed",
                reproducibility="unusual_inputs",
                reproducibility_reason=None,
            ),
            id="mixed_without_security_not_identical",
        ),
        pytest.param(
            security_doc(
                {**QUOTE_LABEL, "kind": "security"},
                {**text_op("cat", "cat -"), "kind": "compat"},
                kind="mixed",
                needed_from="26.1",
                galaxy_change=GALAXY_CHANGE,
                upstream=[],
                advisory=ADVISORY,
            ),
            id="mixed_advisory_without_kind",
        ),
        pytest.param(
            security_doc({"replace_text": {**QUOTE_LABEL["replace_text"], "note": "x"}}), id="unknown_key_in_op_body"
        ),
        pytest.param(security_doc({**QUOTE_LABEL, "note": "x"}), id="unknown_key_beside_op_type"),
        pytest.param(
            security_doc(QUOTE_LABEL, script_sha256={"path": "s.py", "sha256": "0" * 64, "note": "x"}),
            id="unknown_key_in_script_sha256",
        ),
        pytest.param(security_doc(QUOTE_LABEL, advisory={**ADVISORY, "kind": "other"}), id="advisory_unknown_kind"),
        pytest.param(
            security_doc(
                {**QUOTE_LABEL, "kind": "security"},
                {
                    "replace_element": {
                        "path": "requirements/requirement",
                        "old": '<requirement type="package">a</requirement>',
                        "new": '<requirement type="package" version="2">a</requirement>',
                        "occurrences": 1,
                    },
                    "kind": "compat",
                },
                kind="mixed",
                needed_from="26.1",
                galaxy_change=GALAXY_CHANGE,
                upstream=[],
            ),
            id="mixed_compat_op_touches_dependencies",
        ),
    ],
)
def test_invalid_patch_files_are_rejected(doc: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        PatchFile.model_validate(doc)


# Metadata Galaxy doesn't act on: a value that fails validation is left out and named, the rest of the file loads.
@pytest.mark.parametrize(
    "fields,dropped",
    [
        pytest.param(
            {"upstream": [{"repo": "o/r", "pr": 1}]},
            ["upstream[0] dropped (merge_commit: Field required)"],
            id="upstream_without_merge_commit",
        ),
        pytest.param(
            {"upstream": [UPSTREAM, {k: v for k, v in UPSTREAM.items() if k != "pr"}]},
            ["upstream[1] dropped (pr: Field required)"],
            id="upstream_without_pr",
        ),
        pytest.param(
            {"upstream": [{**UPSTREAM, "pr": "12"}, UPSTREAM]},
            ["upstream[0] dropped (pr: Input should be a valid integer)"],
            id="upstream_pr_string",
        ),
        *[
            pytest.param(
                {"upstream": [{**UPSTREAM, "merge_state": v}]},
                ["upstream[0] dropped (merge_state: Input should be 'applied' or 'mismatch')"],
                id=f"merge_state_{v!r}",
            )
            for v in (1, True)
        ],
        *[
            pytest.param(
                {"upstream": [{**UPSTREAM, "subset": True, field: v}]},
                [f"upstream[0] dropped ({field}: {why})"],
                id=f"{field}_{v!r}",
            )
            for field in ("dropped", "variant")
            for v, why in (("", "String should have at least 1 character"), (1, "Input should be a valid string"))
        ],
        pytest.param(
            {"upstream": [{**UPSTREAM, "kind": "other"}]},
            ["upstream[0] dropped (kind: Input should be 'python2to3', 'security' or 'compat')"],
            id="upstream_unknown_kind",
        ),
        pytest.param(
            {"upstream": "owner1/tools#1"}, ["upstream dropped (Input should be a valid list)"], id="upstream"
        ),
        pytest.param(
            {"galaxy_change": GALAXY_CHANGE[0]},
            ["galaxy_change dropped (Input should be a valid list)"],
            id="galaxy_change",
        ),
        pytest.param(
            {"galaxy_change": [{"repo": "galaxyproject/galaxy", "pr": "x"}, *GALAXY_CHANGE]},
            ["galaxy_change[0] dropped (pr: Input should be a valid integer)"],
            id="galaxy_change_entry",
        ),
        pytest.param(
            {"reproducibility_reason": ["x"]},
            ["reproducibility_reason dropped (Input should be a valid string)"],
            id="reproducibility_reason",
        ),
        *[
            pytest.param(
                {"provenance": v}, ["provenance dropped (Input should be a valid dictionary)"], id=f"provenance_{t}"
            )
            for t, v in (
                ("list", ["authored_against"]),
                ("pairs", [["authored_against", "x"]]),
                ("str", "authored_against"),
                ("int", 1),
            )
        ],
        pytest.param(
            {"provenance": {1: "x"}},
            ["provenance dropped ([1][key]: Input should be a valid string)"],
            id="provenance_non_string_key",
        ),
    ],
)
def test_invalid_metadata_is_dropped_and_named(fields: dict[str, Any], dropped: list[str]) -> None:
    doc = security_doc(QUOTE_LABEL, **fields)
    patch = PatchFile.model_validate(doc)
    assert patch.dropped == dropped
    assert patch.ignored == []
    # the valid upstream and galaxy_change entries stay, in order
    if isinstance(doc.get("upstream"), list):
        assert [u.model_dump(exclude_unset=True) for u in patch.upstream] == [
            u for u in doc["upstream"] if u == UPSTREAM
        ]
    if isinstance(doc.get("galaxy_change"), list):
        assert [g.model_dump(exclude_unset=True) for g in patch.galaxy_change or []] == GALAXY_CHANGE
    for field in ("reproducibility_reason", "provenance"):
        if field in fields:
            assert getattr(patch, field) is None and field not in patch.model_fields_set


def test_dropping_every_galaxy_change_entry_drops_the_field() -> None:
    patch = PatchFile.model_validate(compat_doc(QUOTE_LABEL, galaxy_change=[{"repo": "galaxyproject/galaxy", "pr": 0}]))
    assert patch.galaxy_change is None
    assert patch.dropped == ["galaxy_change[0] dropped (pr: Input should be greater than 0)"]


def test_invalid_metadata_beside_an_invalid_op_still_rejects_the_file() -> None:
    doc = security_doc({**QUOTE_LABEL, "note": "x"}, upstream=[{**UPSTREAM, "pr": "12"}])
    with pytest.raises(ValidationError, match="note"):
        PatchFile.model_validate(doc)


def fragment_docs(fragment: str) -> dict[str, tuple[str, dict[str, Any]]]:
    """``fragment`` in each fragment field of an op, with the field's name."""
    other = "<help>Other help.</help>"
    return {
        "replace_element_old": (
            "old",
            security_doc({"replace_element": {"path": "help", "old": fragment, "new": other, "occurrences": 1}}),
        ),
        "replace_element_new": (
            "new",
            security_doc({"replace_element": {"path": "help", "old": other, "new": fragment, "occurrences": 1}}),
        ),
        "add_element_new": ("new", security_doc({"add_element": {"parent": ".", "new": fragment, "occurrences": 1}})),
        "remove_element_old": (
            "old",
            security_doc({"remove_element": {"path": "help", "old": fragment, "occurrences": 1}}),
        ),
    }


# The fragment parser resolves no declared entity: one stays an entity node, so the element's text reads empty and
# the patched tool doesn't parse again.
FRAGMENTS_WITH_A_DOCTYPE = [
    pytest.param('<!DOCTYPE help [<!ENTITY e "x">]><help>&e;</help>', id="internal_entity"),
    pytest.param('<!DOCTYPE help [<!ENTITY e SYSTEM "help.ent">]><help>&e;</help>', id="system_entity"),
    pytest.param('<!DOCTYPE help [<!ENTITY e "x">]><help a="&e;"/>', id="entity_in_an_attribute"),
    pytest.param('<!DOCTYPE help [<!ENTITY e "x">]><help/>', id="entity_declaration"),
    pytest.param('<!DOCTYPE help [<!ENTITY % e "x">]><help/>', id="parameter_entity_declaration"),
    pytest.param("<!DOCTYPE help><help/>", id="bare_doctype"),
    pytest.param('<!DOCTYPE help SYSTEM "help.dtd"><help/>', id="external_dtd"),
]
# The predefined entities and character references are read as text.
FRAGMENTS_WITH_PREDEFINED_ENTITIES = [
    *[
        pytest.param(f"<help>a {ref} b</help>", id=ref.strip("&;"))
        for ref in ("&lt;", "&gt;", "&amp;", "&quot;", "&apos;")
    ],
    *[pytest.param(f"<help>a {ref} b</help>", id=ref.strip("&;")) for ref in ("&#36;", "&#10;", "&#x9;")],
    pytest.param('<help a="&quot;&#36;">a &gt; b</help>', id="in_an_attribute"),
    pytest.param("<help><![CDATA[<!DOCTYPE help> <!ENTITY e 'x'> &e;]]></help>", id="doctype_as_cdata_text"),
    pytest.param("<help><!-- <!DOCTYPE help> --></help>", id="doctype_in_a_comment"),
]


@pytest.mark.parametrize("fragment", FRAGMENTS_WITH_A_DOCTYPE)
def test_fragments_with_a_doctype_reject_the_file(fragment: str) -> None:
    for field, doc in fragment_docs(fragment).values():
        with pytest.raises(ValidationError, match=f"{field} may not hold a DOCTYPE or entity declarations"):
            PatchFile.model_validate(doc)


def test_an_undeclared_entity_is_not_an_xml_fragment() -> None:
    for field, doc in fragment_docs("<help>&e;</help>").values():
        with pytest.raises(ValidationError, match=f"{field} is not an XML fragment: Entity 'e' not defined"):
            PatchFile.model_validate(doc)


@pytest.mark.parametrize("fragment", FRAGMENTS_WITH_PREDEFINED_ENTITIES)
def test_fragments_with_predefined_entities_and_character_references_load(fragment: str) -> None:
    for _, doc in fragment_docs(fragment).values():
        PatchFile.model_validate(doc)


def test_entity_references_are_read_from_the_parsed_fragment() -> None:
    assert fragment_has_doctype(parse_fragment("<!DOCTYPE help><help/>"))
    assert not fragment_has_doctype(parse_fragment("<help><![CDATA[<!DOCTYPE help>]]></help>"))
    declared = parse_fragment('<!DOCTYPE help [<!ENTITY e "x">]><help>&e;</help>')
    assert declared.text is None and fragment_has_entity_reference(declared)
    predefined = parse_fragment("<help>a &gt; b &#36;</help>")
    assert predefined.text == "a > b $" and not fragment_has_entity_reference(predefined)
    # an entity node, however it got there
    element = etree.Element("help")
    element.append(etree.Entity("e"))
    assert fragment_has_entity_reference(element)


def test_predefined_entities_in_command_text_apply(probe: XmlToolSource) -> None:
    command = "<command>\ncat '$input1' &gt; '$output1' &amp;&amp;\necho %s &gt;&gt; '$output1'\n    </command>"
    op = {
        "replace_element": {"path": "command", "old": command % "$label", "new": command % "'$label'", "occurrences": 1}
    }
    applied = run(probe, op)
    assert applied.state == APPLIED and applied.tree is not None
    patched = etree.fromstring(etree.tostring(applied.tree))
    assert "echo '$label' >> '$output1'" in (patched.findtext("command") or "")


REVIEW_FINDING_ADVISORY = {**ADVISORY, "fixed_in": "none", "action": "info", "code": "review_finding"}
ADVISORY_ONLY_NO_UPSTREAM: dict[str, Any] = {
    "ops": None,
    "reproducibility": None,
    "reproducibility_doc": None,
    "upstream": [],
}
MIXED_NO_UPSTREAM = security_doc(
    {**QUOTE_LABEL, "kind": "security"},
    {**text_op("cat", "cat -"), "kind": "compat"},
    kind="mixed",
    needed_from="26.1",
    galaxy_change=GALAXY_CHANGE,
    upstream=[],
)
REVIEW_FINDING = security_doc(**ADVISORY_ONLY_NO_UPSTREAM, advisory=REVIEW_FINDING_ADVISORY)
# Ops the collection wrote and an advisory no upstream release fixes: no upstream entry at all.
OPS_AND_REVIEW_FINDING = security_doc(QUOTE_LABEL, upstream=[], advisory=REVIEW_FINDING_ADVISORY)


@pytest.mark.parametrize(
    "doc",
    [
        pytest.param(security_doc(QUOTE_LABEL, upstream=[]), id="security_ops"),
        pytest.param({k: v for k, v in security_doc(QUOTE_LABEL).items() if k != "upstream"}, id="no_upstream_key"),
        pytest.param(security_doc(**ADVISORY_ONLY_NO_UPSTREAM, advisory=ADVISORY), id="advisory_only"),
        pytest.param(security_doc(QUOTE_LABEL, advisory=ADVISORY, upstream=[]), id="ops_and_advisory"),
        pytest.param(compat_doc(QUOTE_LABEL, advisory={**ADVISORY, "kind": "security"}), id="compat_file"),
        pytest.param(MIXED_NO_UPSTREAM, id="mixed"),
        pytest.param({**MIXED_NO_UPSTREAM, "advisory": {**ADVISORY, "kind": "security"}}, id="mixed_advisory"),
        pytest.param(REVIEW_FINDING, id="review_finding_advisory"),
        pytest.param(OPS_AND_REVIEW_FINDING, id="ops_and_review_finding_advisory"),
        # an upstream entry of another kind doesn't need a security entry beside it
        pytest.param(
            security_doc(QUOTE_LABEL, upstream=[{**UPSTREAM, "kind": "compat"}]), id="only_a_compat_upstream_entry"
        ),
    ],
)
def test_security_files_load_without_a_security_upstream_entry(doc: dict[str, Any]) -> None:
    PatchFile.model_validate(doc)


def test_unquoted_needed_from_in_yaml_is_rejected() -> None:
    doc = yaml.safe_load(yaml.safe_dump(compat_doc(QUOTE_LABEL)).replace("'26.1'", "26.1"))
    assert doc["needed_from"] == 26.1
    with pytest.raises(ValidationError, match="needed_from"):
        PatchFile.model_validate(doc)


# --- checks: the model ---

ABSENT_BODY = {"path": "command", "pattern": r"echo \$label >>", "reason": "The label reaches the shell unquoted."}
PRESENT_BODY = {
    "within": ".//param[@name='label']",
    "path": "validator",
    "pattern": r"^\^\[a-z\]\+\$$",
    "reason": "The label has no validator.",
}
ABSENT_CHECK = {"absent": ABSENT_BODY}
EMPTY_CHECK_PATH = "path must be non-empty (an ops selector such as command)"
ROOT_PATTERN = "a pattern needs a path below the tool root, not "
PRESENT_CHECK = {"present": PRESENT_BODY}
CHECKS = [ABSENT_CHECK, PRESENT_CHECK]
# QUOTE_LABEL's fix passes it; the probe tool without the fix fails it
PASSING_CHECKS = [ABSENT_CHECK]
MIXED_SECURITY_AND_COMPAT = security_doc(
    {**QUOTE_LABEL, "kind": "security"},
    {**text_op("cat", "cat -"), "kind": "compat"},
    kind="mixed",
    needed_from="26.1",
    galaxy_change=GALAXY_CHANGE,
    upstream=[{**UPSTREAM, "kind": "security"}],
)


def without(body: dict[str, Any], *keys: str) -> dict[str, Any]:
    return {k: v for k, v in body.items() if k not in keys}


@pytest.mark.parametrize(
    "checks,match",
    [
        pytest.param([{"absent": {**ABSENT_BODY, "note": "x"}}], "note", id="unknown_key_in_absent"),
        pytest.param([{"present": {**PRESENT_BODY, "note": "x"}}], "note", id="unknown_key_in_present"),
        pytest.param([{**ABSENT_CHECK, "note": "x"}], "note", id="unknown_key_beside_check_type"),
        pytest.param([{"forbidden": ABSENT_BODY}], "forbidden", id="unknown_check_type"),
        pytest.param([{**ABSENT_CHECK, **PRESENT_CHECK}], "exactly one of absent, present", id="two_check_types"),
        pytest.param([{}], "exactly one of absent, present", id="no_check_type"),
        pytest.param([{"absent": without(ABSENT_BODY, "path")}], "path", id="absent_without_path"),
        pytest.param([{"absent": without(ABSENT_BODY, "reason")}], "reason", id="absent_without_reason"),
        pytest.param([{"present": without(PRESENT_BODY, "path")}], "path", id="present_without_path"),
        pytest.param([{"present": without(PRESENT_BODY, "reason")}], "reason", id="present_without_reason"),
        pytest.param([{"absent": {**ABSENT_BODY, "pattern": ""}}], "pattern", id="empty_absent_pattern"),
        pytest.param([{"absent": {**ABSENT_BODY, "reason": ""}}], "reason", id="empty_absent_reason"),
        pytest.param([{"present": {**PRESENT_BODY, "pattern": ""}}], "pattern", id="empty_present_pattern"),
        pytest.param([{"present": {**PRESENT_BODY, "reason": ""}}], "reason", id="empty_present_reason"),
        pytest.param([{"present": {**PRESENT_BODY, "within": ""}}], "within", id="empty_within"),
        pytest.param([{"absent": {**ABSENT_BODY, "path": 1}}], "path", id="path_not_a_string"),
        pytest.param([{"absent": {**ABSENT_BODY, "pattern": 1}}], "pattern", id="pattern_not_a_string"),
        pytest.param([{"absent": {**ABSENT_BODY, "reason": ["r"]}}], "reason", id="reason_not_a_string"),
        pytest.param([{"present": {**PRESENT_BODY, "within": True}}], "within", id="within_not_a_string"),
        pytest.param([{"absent": {**ABSENT_BODY, "pattern": "echo ("}}], "doesn't compile", id="absent_pattern"),
        pytest.param([{"present": {**PRESENT_BODY, "pattern": "[a-"}}], "doesn't compile", id="present_pattern"),
        pytest.param([{"absent": {**ABSENT_BODY, "path": "inputs["}}], "invalid selector", id="invalid_path"),
        pytest.param([{"absent": {**ABSENT_BODY, "path": "./@id"}}], "root identity", id="path_root_identity"),
        pytest.param([{"present": {**PRESENT_BODY, "within": "x[0]"}}], "invalid selector", id="invalid_within"),
        pytest.param([{"present": {**PRESENT_BODY, "within": "@version"}}], "root identity", id="within_identity"),
        pytest.param([{"absent": {**ABSENT_BODY, "within": "inputs"}}], "within", id="within_on_absent"),
        *[
            pytest.param([{kind: {**body, "path": ""}}], re.escape(EMPTY_CHECK_PATH), id=f"empty_path_{id}")
            for kind, body, id in (
                ("absent", ABSENT_BODY, "absent"),
                ("absent", without(ABSENT_BODY, "pattern"), "absent_without_pattern"),
                ("present", PRESENT_BODY, "present_within"),
                ("present", without(PRESENT_BODY, "within", "pattern"), "present"),
            )
        ],
        # a check reads an element's own text, and the root's is only the white space before its first child
        *[
            pytest.param([{kind: {**body, "path": path}}], re.escape(f"{ROOT_PATTERN}{path!r}"), id=f"{id}_{path!r}")
            for path in (".", ".[1]")
            for kind, body, id in (
                ("absent", ABSENT_BODY, "absent_pattern_on_the_root"),
                ("present", without(PRESENT_BODY, "within"), "present_pattern_on_the_root"),
            )
        ],
        pytest.param(
            [{"present": {**PRESENT_BODY, "within": ".", "path": "."}}],
            re.escape(f"{ROOT_PATTERN}'.' within '.'"),
            id="present_pattern_on_the_root_within_the_root",
        ),
        pytest.param([], "checks", id="empty_list"),
        pytest.param(ABSENT_CHECK, "checks", id="not_a_list"),
    ],
)
def test_invalid_checks_reject_the_file(checks: Any, match: str) -> None:
    with pytest.raises(ValidationError, match=match):
        PatchFile.model_validate(security_doc(QUOTE_LABEL, checks=checks))


# lxml reads these on an element without children, and refuses them once it compares them with a child. The model
# refuses them first, for their namespaced name.
SELECTORS_REFUSED_BESIDE_A_CHILD = ["{", "{x", ".//{"]


def selector_docs(selector: str) -> dict[str, dict[str, Any]]:
    add = {"parent": "inputs", "new": "<param name='d' type='integer' value='4'/>", "occurrences": 1}
    return {
        "op_path": security_doc(text_op("echo $label >>", "echo '$label' >>", path=selector)),
        "op_parent": security_doc({"add_element": {**add, "parent": selector}}),
        "op_position": security_doc({"add_element": {**add, "position": f"before:{selector}"}}),
        "check_path": security_doc(QUOTE_LABEL, checks=[{"absent": {**ABSENT_BODY, "path": selector}}]),
        "check_within": security_doc(QUOTE_LABEL, checks=[{"present": {**PRESENT_BODY, "within": selector}}]),
    }


@pytest.mark.parametrize("selector", SELECTORS_REFUSED_BESIDE_A_CHILD)
def test_selector_is_valid_tries_a_selector_beside_a_child(selector: str) -> None:
    assert etree.fromstring("<tool/>").findall(selector) == []
    assert not selector_is_valid(selector)


# Names lxml can't create as an element; lxml doesn't check them when it evaluates a selector, which then matches
# nothing.
SELECTORS_WITH_A_TAG_LXML_REJECTS = [
    ("inputs/9x", "9x"),
    ("inputs/param[@name='a']/9x", "9x"),
    ("inputs/1a", "1a"),
    ("inputs/param/1a", "1a"),
    ("inputs/param[1a]", "1a"),
]
# Names lxml can't set as an attribute; lxml doesn't check them when it evaluates a selector, which then matches
# nothing.
SELECTORS_WITH_AN_ATTRIBUTE_LXML_REJECTS = [
    ("inputs/param[@1x]", "1x"),
    ("inputs/param[@1x='v']/validator", "1x"),
]
NOT_EQUAL = "'!=' is not supported by lxml's ElementPath (it matches nothing): "
VALID_SELECTORS = [
    "sanitizer[1]/valid",
    ".//sanitizer[valid][@sanitize]",
    "inputs//param[@name='x']",
    "inputs/param[1]",
    "inputs/param[last()-1]",
    "inputs/param[@name='1a']",
    "inputs//param[@type='text']/sanitizer[@sanitize='False']",
    "inputs/param[@name='a!=b']",
    "inputs/param[@name='a b']",
    'inputs/param[@name="a b"]',
    'inputs/param[@name="it\'s x"]',
    "inputs/*/param[.='x']",
    "inputs/param[@value='{x}']",
    'inputs/param[@value="a{b"]',
    ".",
    "",
]
# the selector_docs places that don't take the tool root (check_path's check has a pattern)
ROOT_REFUSED_AT = {".": {"op_position", "check_path"}, "": {"op_position", "check_path", "check_within"}}
# lxml reads a prefixed name ("x:y") only with a prefix map, and Python's ElementPath tokenizer refuses it without
# one: an invalid selector on every Python.
SELECTORS_PYTHON_MAY_NOT_TOKENIZE = ["inputs/param[@x:y]"]


@pytest.mark.parametrize("selector,name", SELECTORS_WITH_A_TAG_LXML_REJECTS)
def test_selectors_with_a_tag_lxml_rejects_reject_the_file(selector: str, name: str) -> None:
    for doc in selector_docs(selector).values():
        with pytest.raises(ValidationError, match=re.escape(f"invalid tag name {name!r} in selector {selector!r}")):
            PatchFile.model_validate(doc)


@pytest.mark.parametrize("selector,name", SELECTORS_WITH_AN_ATTRIBUTE_LXML_REJECTS)
def test_selectors_with_an_attribute_lxml_rejects_reject_the_file(selector: str, name: str) -> None:
    expected = f"invalid attribute name {name!r} in selector {selector!r}"
    for doc in selector_docs(selector).values():
        with pytest.raises(ValidationError, match=re.escape(expected)):
            PatchFile.model_validate(doc)


NOT_EQUAL_SELECTOR = "inputs//param[@type!='data']/sanitizer[1]"
SPACED_NOT_EQUAL_SELECTOR = "inputs//param[@type != 'data']/sanitizer[1]"


@pytest.mark.parametrize(
    "selector,expected",
    [
        pytest.param(NOT_EQUAL_SELECTOR, NOT_EQUAL + NOT_EQUAL_SELECTOR, id="attribute"),
        pytest.param("inputs/param[tag!='x']", NOT_EQUAL + "inputs/param[tag!='x']", id="tag"),
        # white space outside a quoted value is refused before the "!=" rule
        pytest.param(
            SPACED_NOT_EQUAL_SELECTOR,
            f"whitespace outside a quoted value in selector {SPACED_NOT_EQUAL_SELECTOR!r}",
            id="spaced",
        ),
    ],
)
def test_selectors_with_not_equal_reject_the_file(selector: str, expected: str) -> None:
    for doc in selector_docs(selector).values():
        with pytest.raises(ValidationError, match=re.escape(expected)):
            PatchFile.model_validate(doc)


# lxml reads white space between steps as a step with an empty tag name, and raises only when it evaluates it; it
# accepts a spaced predicate, which selectors don't write, so that they keep one form.
SELECTORS_WITH_WHITESPACE_OUTSIDE_QUOTES = [
    "inputs/param x",
    "inputs ",
    " inputs",
    "inputs/param[@name = 'x']",
    "inputs/\tparam",
    "a\nb",
    " ",
]


@pytest.mark.parametrize("selector", SELECTORS_WITH_WHITESPACE_OUTSIDE_QUOTES)
def test_selectors_with_whitespace_outside_quotes_reject_the_file(selector: str) -> None:
    for where, doc in selector_docs(selector).items():
        expected = f"whitespace outside a quoted value in selector {selector!r}"
        # a position's child starts with no white space and has no line break, or the position has the wrong shape
        if where == "op_position" and (selector[0].isspace() or "\n" in selector):
            position = f"before:{selector}"
            expected = f"position must be first, last, before:<path> or after:<path>, not {position!r}"
        with pytest.raises(ValidationError, match=re.escape(expected)):
            PatchFile.model_validate(doc)


@pytest.mark.parametrize(
    "selector,expected",
    [
        pytest.param("inputs/param", False, id="none"),
        pytest.param("inputs/param x", True, id="between_steps"),
        pytest.param("inputs/param ", True, id="trailing"),
        pytest.param("\tinputs", True, id="leading_tab"),
        pytest.param("a\nb", True, id="line_break"),
        pytest.param("inputs/\u00a0param", True, id="no_break_space"),
        pytest.param("inputs/param[@name='a b']", False, id="single_quoted"),
        pytest.param('inputs/param[@name="a b"]', False, id="double_quoted"),
        pytest.param('inputs/param[@name="it\'s x"]', False, id="single_quote_in_double_quotes"),
        pytest.param("inputs/param[@name='say \"a b\"']", False, id="double_quotes_in_single_quotes"),
        pytest.param("inputs/param[@name='a'] ", True, id="after_a_quoted_value"),
        pytest.param("inputs/param[@name='a b", False, id="unterminated_quote"),
        pytest.param("inputs/param[@name = 'a b", True, id="before_an_unterminated_quote"),
        pytest.param("", False, id="root_empty"),
    ],
)
def test_selector_has_whitespace_outside_quotes(selector: str, expected: bool) -> None:
    assert selector_has_whitespace_outside_quotes(selector) is expected


# Tool XML has no namespaced names. lxml and Python 3.8's ElementPath read "{urn:x}a!b:c" as one tag, where Python
# 3.10+'s splits it at "!" and can't read the "b:c" left over; and a quote inside the braces ("{urn:'x}param x") would
# hide what follows from the white space scan.
SELECTORS_WITH_A_NAMESPACED_NAME = [
    *SELECTORS_REFUSED_BESIDE_A_CHILD,
    "{}",
    "{a",
    "{urn:x}command",
    "inputs/{",
    "inputs/{a}",
    "{urn:'x}param x",
    "{urn:x}inputs/{urn:x}param",
    "inputs/param[@{urn:x}name]",
    "inputs/param[@{]",
    "inputs/{urn:x}a!b:c",
    "inputs/param[{urn:x}a!b:c]",
    "inputs/{urn:x}!a:b",
]


@pytest.mark.parametrize("selector", SELECTORS_WITH_A_NAMESPACED_NAME)
def test_selectors_with_a_namespaced_name_reject_the_file(selector: str) -> None:
    for doc in selector_docs(selector).values():
        with pytest.raises(
            ValidationError, match=re.escape(f"namespaced name outside a quoted value in selector {selector!r}")
        ):
            PatchFile.model_validate(doc)


@pytest.mark.parametrize(
    "selector,outside",
    [
        pytest.param("inputs/param", "inputs/param", id="none"),
        pytest.param("param[@name='a b']/x", "param[@name=]/x", id="single_quoted"),
        pytest.param('param[@name="a b"]/x', "param[@name=]/x", id="double_quoted"),
        pytest.param('param[@name="it\'s"][@v=\'say "x"\']', "param[@name=][@v=]", id="the_other_quote_inside"),
        pytest.param("{urn:'x}param x", "{urn:", id="quote_inside_braces"),
        pytest.param("param[@name='a b", "param[@name=", id="unterminated_quote"),
        pytest.param("", "", id="root_empty"),
    ],
)
def test_selector_outside_quotes(selector: str, outside: str) -> None:
    assert "".join(selector_outside_quotes(selector)) == outside


@pytest.mark.parametrize(
    "selector,expected",
    [
        pytest.param("inputs/param", False, id="none"),
        pytest.param("{urn:x}inputs", True, id="leading"),
        pytest.param("inputs/{urn:x}param", True, id="step"),
        pytest.param("inputs/param[@{urn:x}name]", True, id="attribute"),
        pytest.param("inputs/{", True, id="lone"),
        pytest.param("inputs/param[@value='{x}']", False, id="single_quoted"),
        pytest.param('inputs/param[@value="a{b"]', False, id="double_quoted"),
        pytest.param("inputs/param[@value='a'][@{]", True, id="after_a_quoted_value"),
        pytest.param("inputs/param[@value='{", False, id="unterminated_quote"),
        pytest.param("{urn:'x}param x", True, id="quote_inside_braces"),
        pytest.param("inputs/x}", False, id="closing_only"),
        pytest.param("", False, id="root_empty"),
    ],
)
def test_selector_has_brace_outside_quotes(selector: str, expected: bool) -> None:
    assert selector_has_brace_outside_quotes(selector) is expected


def test_a_quote_inside_braces_hides_white_space_from_the_scan() -> None:
    # the white space scan reads the quote as opening a value; lxml raises on the white space step once the namespaced
    # one selects an element with a child, so the namespaced name rule refuses the selector
    selector = "inputs/{urn:'x}param x"
    assert not selector_has_whitespace_outside_quotes(selector)
    tool = etree.fromstring('<tool><inputs><param xmlns="urn:\'x"><x/></param></inputs></tool>')
    with pytest.raises(ValueError, match="Empty tag name"):
        tool.findall(selector)
    with pytest.raises(
        ValidationError, match=re.escape(f"namespaced name outside a quoted value in selector {selector!r}")
    ):
        make_check("absent", path=selector)


def test_lxml_matches_nothing_with_not_equal() -> None:
    tool = etree.fromstring('<tool><inputs><param name="x" type="text"><sanitizer/></param></inputs></tool>')
    assert tool.findall(NOT_EQUAL_SELECTOR) == []
    # where XPath's != selects the sanitizer
    assert tool.xpath(f"count({NOT_EQUAL_SELECTOR})") == 1


@pytest.mark.parametrize("selector", SELECTORS_PYTHON_MAY_NOT_TOKENIZE)
def test_selectors_python_may_not_tokenize_reject_the_file(selector: str) -> None:
    for doc in selector_docs(selector).values():
        with pytest.raises(ValidationError, match=re.escape(f"invalid selector {selector!r}")):
            PatchFile.model_validate(doc)


@pytest.mark.parametrize("selector", VALID_SELECTORS)
def test_valid_selectors_are_read(selector: str) -> None:
    for where, doc in selector_docs(selector).items():
        if where not in ROOT_REFUSED_AT.get(selector, set()):
            PatchFile.model_validate(doc)


def add_element_at(position: str) -> dict[str, Any]:
    new = "<param name='d' type='integer' value='4'/>"
    return security_doc({"add_element": {"parent": "inputs", "new": new, "position": position, "occurrences": 1}})


@pytest.mark.parametrize(
    "position,expected",
    [
        pytest.param("before:param[", "invalid selector 'param['", id="invalid_selector"),
        pytest.param("after:param/1a", "invalid tag name '1a' in selector 'param/1a'", id="tag"),
        pytest.param("after:param[@type!='data']", f"{NOT_EQUAL}param[@type!='data']", id="not_equal"),
        pytest.param("before:param[@1x]", "invalid attribute name '1x' in selector 'param[@1x]'", id="attribute"),
        pytest.param("before:@id", "selector '@id' targets a root identity attribute", id="root_identity"),
        pytest.param("before:param x", "whitespace outside a quoted value in selector 'param x'", id="whitespace"),
        # the child starts with no white space
        pytest.param("before: param", "position must be", id="leading_whitespace"),
        pytest.param("middle", "position must be first, last, before:<path> or after:<path>, not 'middle'", id="shape"),
        pytest.param("beside:param", "position must be", id="side"),
        pytest.param("after:", "position must be", id="no_child"),
        # the tool root has no siblings
        pytest.param("before:.", "position must be", id="root"),
    ],
)
def test_add_element_position_child_is_validated_as_a_selector(position: str, expected: str) -> None:
    with pytest.raises(ValidationError, match=re.escape(expected)):
        PatchFile.model_validate(add_element_at(position))


@pytest.mark.parametrize(
    "position", ["first", "last", "before:param[@name='x']", "after:param[1]", "after:param[@name='a b']"]
)
def test_add_element_positions_are_read(position: str) -> None:
    PatchFile.model_validate(add_element_at(position))


# Selectors other than "." that select the tool root in lxml, or read as selecting it ("././.[1]": lxml's position
# predicates never select the root, and the rule counts a predicate as true)
SELECTORS_OF_THE_ROOT = [
    "./.",
    "././.[1]",
    "inputs/..",
    "./inputs/..",
    "inputs/param/../..",
    ".//command/..",
]
# Selectors that stay below the root, ".." steps and ".." in a quoted value included
SELECTORS_BELOW_THE_ROOT = [
    "inputs",
    "inputs/param/..",
    "./inputs",
    "inputs/./param",
    ".//param",
    "inputs/param[@name='..']",
]
SELECTS_ROOT_TOOL = "<tool><inputs><param name='a'/></inputs><command/></tool>"


def root_selector_docs(selector: str) -> dict[str, tuple[dict[str, Any], str]]:
    """Each place the tool root is refused at, with ``selector`` there and the message refusing the root."""
    pattern_check = {"pattern": "x", "reason": "r"}
    position = f"before:{selector}"
    return {
        "replace_element": (
            security_doc({"replace_element": {"path": selector, "old": "<x/>", "new": "<y/>", "occurrences": 1}}),
            f"selector {selector!r} targets the tool root",
        ),
        "remove_element": (
            security_doc({"remove_element": {"path": selector, "old": "<x/>", "occurrences": 1}}),
            f"selector {selector!r} targets the tool root",
        ),
        "add_element_position": (
            add_element_at(position),
            f"position must be first, last, before:<path> or after:<path>, not {position!r}",
        ),
        "absent_pattern": (
            security_doc(QUOTE_LABEL, checks=[{"absent": {"path": selector, **pattern_check}}]),
            f"{ROOT_PATTERN}{selector!r}",
        ),
        "present_pattern": (
            security_doc(QUOTE_LABEL, checks=[{"present": {"path": selector, **pattern_check}}]),
            f"{ROOT_PATTERN}{selector!r}",
        ),
        "within_pattern_on_dot": (
            security_doc(QUOTE_LABEL, checks=[{"present": {"within": selector, "path": ".", **pattern_check}}]),
            f"{ROOT_PATTERN}'.' within {selector!r}",
        ),
    }


@pytest.mark.parametrize("where", list(root_selector_docs(".")))
@pytest.mark.parametrize("selector", SELECTORS_OF_THE_ROOT)
def test_selectors_of_the_root_are_refused_where_the_root_is(selector: str, where: str) -> None:
    doc, expected = root_selector_docs(selector)[where]
    with pytest.raises(ValidationError, match=re.escape(expected)):
        PatchFile.model_validate(doc)


@pytest.mark.parametrize("selector", SELECTORS_BELOW_THE_ROOT)
def test_selectors_below_the_root_are_read_where_the_root_is_refused(selector: str) -> None:
    for doc, _ in root_selector_docs(selector).values():
        PatchFile.model_validate(doc)


@pytest.mark.parametrize("selector", SELECTORS_OF_THE_ROOT)
def test_checks_without_a_pattern_may_select_the_root(selector: str) -> None:
    checks = [
        {"absent": {"path": selector, "reason": "r"}},
        {"present": {"path": selector, "reason": "r"}},
        {"present": {"within": "inputs", "path": selector, "reason": "r"}},
        {"present": {"within": selector, "path": ".", "reason": "r"}},
    ]
    PatchFile.model_validate(security_doc(QUOTE_LABEL, checks=checks))


@pytest.mark.parametrize(
    "within,path,refused",
    [
        pytest.param("inputs", ".", False, id="the_within_element"),
        pytest.param("inputs", "..", True, id="parent_of_a_root_child"),
        pytest.param("inputs/param", "..", False, id="parent_below_the_root"),
        pytest.param("inputs/param", "../..", True, id="grandparent"),
        pytest.param("./.", ".", True, id="root_within"),
    ],
)
def test_a_pattern_under_within_needs_a_path_below_the_root(within: str, path: str, refused: bool) -> None:
    doc = security_doc(
        QUOTE_LABEL, checks=[{"present": {"within": within, "path": path, "pattern": "x", "reason": "r"}}]
    )
    if refused:
        with pytest.raises(ValidationError, match=re.escape(f"{ROOT_PATTERN}{path!r} within {within!r}")):
            PatchFile.model_validate(doc)
    else:
        PatchFile.model_validate(doc)


@pytest.mark.parametrize(
    "selector,expected",
    [
        *[pytest.param(s, True, id=f"root_{s}") for s in ["", ".", ".[1]", "[@name]", "*/..", *SELECTORS_OF_THE_ROOT]],
        *[pytest.param(s, False, id=f"below_{s}") for s in ["..", "inputs/../..", "inputs/", "./", ".inputs"]],
        *[pytest.param(s, False, id=f"below_{s}") for s in SELECTORS_BELOW_THE_ROOT],
        # with "//", the root is selected when some element below it has the tag
        pytest.param(".//*/../..", True, id="descendant_grandparent"),
        pytest.param("inputs//param/../..", True, id="descendant_under_a_child"),
        pytest.param("inputs//param/..", False, id="descendant_parent_under_a_child"),
    ],
)
def test_selects_root(selector: str, expected: bool) -> None:
    assert selects_root(selector) is expected


@pytest.mark.parametrize(
    "within,path,expected",
    [
        pytest.param("inputs", ".", False, id="the_within_element"),
        pytest.param("inputs", "..", True, id="parent"),
        pytest.param("inputs/", "..", False, id="trailing_slash_reads_as_star"),
        pytest.param("./.", ".", True, id="root_within"),
        pytest.param(".", "inputs", False, id="child_of_a_root_within"),
        pytest.param(".//param", "../..", True, id="descendant"),
    ],
)
def test_selects_root_within(within: str, path: str, expected: bool) -> None:
    assert selects_root(path, within) is expected


@pytest.mark.parametrize(
    "selector", ["", ".", "..", "inputs/", "*/..", *SELECTORS_OF_THE_ROOT, *SELECTORS_BELOW_THE_ROOT]
)
def test_selects_root_agrees_with_lxml(selector: str) -> None:
    tool = etree.fromstring(SELECTS_ROOT_TOOL)
    selected = any(element is tool for element in find(tool, selector))
    # lxml's position predicates never select the root; the rule reads ".[1]" as the root
    assert selects_root(selector) is (selected or selector.endswith(".[1]"))


@pytest.mark.parametrize(
    "selector,tags",
    [
        pytest.param("inputs/param", ["inputs", "param"], id="steps"),
        pytest.param(".//sanitizer[valid][@sanitize]", ["sanitizer", "valid"], id="predicate_tag"),
        pytest.param("inputs/param[validator='v']/x", ["inputs", "param", "validator", "x"], id="compared_tag"),
        pytest.param("inputs/param[@name='a']/validator", ["inputs", "param", "validator"], id="attribute"),
        pytest.param("inputs/param[@name='1a']", ["inputs", "param"], id="compared_value"),
        pytest.param("inputs/*/param[.='x']", ["inputs", "param"], id="wildcard_and_self"),
        pytest.param("inputs/param[1]/validator", ["inputs", "param", "validator"], id="position"),
        pytest.param("inputs/param[last()-1]", ["inputs", "param"], id="function_and_negative_offset"),
        pytest.param("inputs/param[1a]", ["inputs", "param", "1a"], id="not_a_position"),
        pytest.param("inputs/1/param", ["inputs", "1", "param"], id="number_outside_a_predicate"),
        pytest.param("{urn:x}inputs//{urn:x}param", ["{urn:x}inputs", "{urn:x}param"], id="namespaced"),
        pytest.param("inputs/param/..", ["inputs", "param"], id="parent"),
        pytest.param(".", [], id="root_dot"),
        pytest.param("", [], id="root_empty"),
    ],
)
def test_selector_tags(selector: str, tags: list[str]) -> None:
    assert selector_tags(selector) == tags


def test_invalid_selector_tags_lists_the_names_lxml_rejects_in_order() -> None:
    assert invalid_selector_tags("inputs/{a}/param[1a]/1/{") == ["{a}", "1a", "1", "{"]
    assert invalid_selector_tags(".//sanitizer[valid][@sanitize='1a']") == []


@pytest.mark.parametrize(
    "selector,attributes",
    [
        pytest.param("inputs/param[@name][@type='text']/validator[@type]", ["name", "type", "type"], id="in_order"),
        pytest.param("inputs/param[@{urn:x}name='v']", ["{urn:x}name"], id="namespaced"),
        pytest.param("inputs/param[@name='type']/validator", ["name"], id="compared_value"),
        pytest.param("inputs/param[validator='v'][1]/sanitizer", [], id="tags_and_positions"),
        pytest.param("inputs/param[@ name]", ["name"], id="white_space"),
        pytest.param(".", [], id="root_dot"),
        pytest.param("", [], id="root_empty"),
    ],
)
def test_selector_attributes(selector: str, attributes: list[str]) -> None:
    assert selector_attributes(selector) == attributes


def test_invalid_selector_attributes_lists_the_names_lxml_rejects_in_order() -> None:
    assert invalid_selector_attributes("inputs/param[@1x][@name='{'][@{]/validator[@-a]") == ["1x", "{", "-a"]
    assert invalid_selector_attributes("inputs/param[@{urn:x}name][@type='1x']") == []


@pytest.mark.parametrize(
    "selector,expected",
    [
        pytest.param("inputs//param[@type!='data']", True, id="attribute"),
        pytest.param("inputs/param[tag!='x']", True, id="tag"),
        pytest.param("inputs/param[.!='x']", True, id="self"),
        pytest.param("inputs/param[@type != 'x']", True, id="spaced"),
        pytest.param("inputs/param[@type!= 'x']", True, id="space_after"),
        pytest.param("inputs/param[@name='a!=b']", False, id="in_a_value"),
        pytest.param('inputs/param[@name="a!=b"]', False, id="in_a_double_quoted_value"),
        pytest.param("inputs/param[@type='x']", False, id="equal"),
        pytest.param("inputs/param[@type! ='x']", False, id="apart"),
        pytest.param(".", False, id="root"),
    ],
)
def test_selector_uses_not_equal(selector: str, expected: bool) -> None:
    # the same answer on every Python, though 3.8's and 3.9's tokenizers don't know "!="
    assert selector_uses_not_equal(selector) is expected


# Selectors whose steps clearly reach, or clearly don't reach, a requirements, requirement or container element.
SELECTORS_REACHING_DEPENDENCIES = [
    "requirements",
    "requirements/requirement",
    "requirements/container",
    ".//requirement",
    "./requirements/requirement[1]",
    "requirements/requirement[@type='package']",
    "requirements/requirement[@type='package'][.='samtools']",
    # a step naming one counts wherever it is
    "inputs/requirement",
    # a wildcard that can land on one, or a parent step
    "*",
    "*[1]",
    ".//*",
    "*/*",
    "requirements/*",
    "./",
    "requirements/",
    "..",
    ".//param/..",
    "inputs//param/..",
    "requirements/requirement/..",
    "requirements/*/..",
    "requirements/.",
    # selectors lxml refuses (the model rejects them first) or with steps this doesn't read
    "//container",
    "/tool/requirements/*",
    "/inputs",
    "//param[@value='requirements']",
    "requirements//.",
    ".//.",
    "inputs//.",
    ".//node()",
    "command/@x",
]
SELECTORS_NOT_REACHING_DEPENDENCIES = [
    "command",
    "inputs/param[@name='label']",
    ".//param/sanitizer/valid",
    "configfiles/configfile[@name='script']",
    "outputs/data[@format='txt']",
    ".",
    "",
    # the words in a predicate: what it tests isn't selected
    "param[@name='container_type']",
    "inputs/param[@name='container_type']",
    ".//param[@value='requirements']",
    "inputs/param[requirement]",
    "inputs/param[.='container']",
    'outputs/data[@name="requirements_log"]',
    "inputs/conditional[@name='container']/param[@name='requirement_type']",
    # a wildcard below another element
    "inputs/*",
    "inputs/",
    "inputs//*",
    ".//param/sanitizer/*",
    "*/param",
    "requirements/requirement/*",
    "requirements/../inputs",
    # a parent step reads as the step before the one it undoes
    "inputs/param/..",
    "inputs/*/..",
    "*/..",
    "requirements/..",
    "inputs/.",
    "inputs/./param",
    # above the root lxml selects nothing; the steps after it are read as usual
    "../inputs",
]


@pytest.mark.parametrize(
    "selector,expected",
    [
        *[pytest.param(s, True, id=f"reaches:{s}") for s in SELECTORS_REACHING_DEPENDENCIES],
        *[pytest.param(s, False, id=f"doesnt_reach:{s}") for s in SELECTORS_NOT_REACHING_DEPENDENCIES],
    ],
)
def test_selector_reaching_dependencies(selector: str, expected: bool) -> None:
    assert selector_reaches_dependencies(selector) is expected


REQUIREMENTS_TOOL = """<tool id="t" name="t" version="1">
    <requirements>
        <requirement type="package" version="1">a</requirement>
        <container type="docker">b</container>
        <resource type="cores_min">1</resource>
    </requirements>
    <command>x</command>
    <inputs>
        <param name="container_type" type="select"><option value="requirements">r</option></param>
        <conditional name="c"><param name="s" type="select"/><when value="a"><param name="p" type="text"/></when></conditional>
    </inputs>
    <outputs><data name="o" format="txt"/></outputs>
</tool>"""


def selects_a_dependency_element(selector: str) -> bool:
    tool = etree.fromstring(REQUIREMENTS_TOOL)
    requirements = tool.find("requirements")
    assert requirements is not None
    # a dependency: a package or container requirement, or the requirements element holding them (not resource or
    # credentials elements)
    return any(
        e is requirements or (e.getparent() is requirements and e.tag in ("requirement", "container"))
        for e in find(tool, selector)
    )


@pytest.mark.parametrize("selector", SELECTORS_REACHING_DEPENDENCIES + SELECTORS_NOT_REACHING_DEPENDENCIES)
def test_selector_reaching_dependencies_agrees_with_lxml(selector: str) -> None:
    if not selector_is_valid(selector):
        pytest.skip("lxml refuses the selector")
    if selects_a_dependency_element(selector):
        assert selector_reaches_dependencies(selector)


def test_selector_reaching_dependencies_never_misses_what_lxml_selects() -> None:
    steps = ["requirements", "requirement", "container", "resource", "inputs", "param", "when", "*", ".", ".."]
    checked = 0
    for n in (1, 2, 3, 4):
        for parts in itertools.product(steps, repeat=n):
            for separators in itertools.product(["/", "//"], repeat=n - 1):
                selector = parts[0] + "".join(sep + part for sep, part in zip(separators, parts[1:]))
                if selector_is_valid(selector) and selects_a_dependency_element(selector):
                    assert selector_reaches_dependencies(selector), selector
                    checked += 1
    assert checked > 500


@pytest.mark.parametrize(
    "op,expected",
    [
        pytest.param(text_op("probe", "probe2", path="requirements/requirement"), True, id="selector"),
        pytest.param(
            {"add_element": {"parent": ".", "new": "<requirements/>", "position": "first", "occurrences": 1}},
            True,
            id="fragment",
        ),
        pytest.param(
            {
                "replace_element": {
                    "path": "inputs/param[@name='label']",
                    "old": '<param name="label" type="text"/>',
                    "new": '<param name="label" type="text"><requirement type="package">x</requirement></param>',
                    "occurrences": 1,
                }
            },
            True,
            id="nested_fragment",
        ),
        pytest.param(QUOTE_LABEL, False, id="command"),
        pytest.param(
            {"add_element": {"parent": "inputs", "new": '<param name="z" type="text"/>', "occurrences": 1}},
            False,
            id="other_element",
        ),
    ],
)
def test_op_touches_dependencies(op: dict[str, Any], expected: bool) -> None:
    assert op_touches_dependencies(PatchOp.model_validate(op).body) is expected


@pytest.mark.parametrize(
    "selector,expected",
    [
        pytest.param("inputs/9x", re.escape("invalid tag name '9x' in selector 'inputs/9x'"), id="tag_lxml_rejects"),
        pytest.param(
            SELECTORS_PYTHON_MAY_NOT_TOKENIZE[0],
            re.escape(f"invalid selector {SELECTORS_PYTHON_MAY_NOT_TOKENIZE[0]!r}"),
            id="python_may_not_tokenize",
        ),
        # before "!=" was refused, the op and the check matched nothing
        pytest.param(NOT_EQUAL_SELECTOR, re.escape(NOT_EQUAL + NOT_EQUAL_SELECTOR), id="not_equal"),
        pytest.param(
            "inputs/param[@1x]",
            re.escape("invalid attribute name '1x' in selector 'inputs/param[@1x]'"),
            id="attribute",
        ),
        # before tag names were checked, the op raised while the tool loaded and the check counted as failing
        pytest.param(
            "inputs/{", re.escape("namespaced name outside a quoted value in selector 'inputs/{'"), id="namespaced"
        ),
        # before Python's tokenizer was tried, it raised SyntaxError on 3.10+ while the file was read
        pytest.param(
            "inputs/{urn:x}a!b:c",
            re.escape("namespaced name outside a quoted value in selector 'inputs/{urn:x}a!b:c'"),
            id="namespaced_python_may_not_tokenize",
        ),
        # before white space outside a quoted value was refused, the op raised while the tool loaded and the check
        # counted as failing
        pytest.param(
            "inputs/param x",
            re.escape("whitespace outside a quoted value in selector 'inputs/param x'"),
            id="whitespace",
        ),
    ],
)
def test_a_selector_the_model_refuses_keeps_the_tool_from_loading(
    tmp_path: Path, probe: XmlToolSource, caplog: pytest.LogCaptureFixture, selector: str, expected: str
) -> None:
    for where, doc in selector_docs(selector).items():
        root = write_collection(tmp_path / where, {LOCAL_PROBE: doc})
        caplog.clear()
        with caplog.at_level(logging.ERROR, logger="galaxy.tool_util.patches"):
            assert refusal(load_db(root), probe) == refusal_line(), where
        assert any(
            "is invalid, skipped" in r.getMessage() and re.search(expected, r.getMessage()) for r in caplog.records
        ), where


@pytest.mark.parametrize(
    "check,expected",
    [
        pytest.param({"absent": {**ABSENT_BODY, "path": ""}}, EMPTY_CHECK_PATH, id="empty_path"),
        pytest.param({"absent": {**ABSENT_BODY, "path": "."}}, f"{ROOT_PATTERN}'.'", id="absent_pattern_on_the_root"),
        pytest.param(
            {"present": {**without(PRESENT_BODY, "within"), "path": "."}},
            f"{ROOT_PATTERN}'.'",
            id="present_pattern_on_the_root",
        ),
        pytest.param(
            {"absent": {**ABSENT_BODY, "path": "inputs/.."}},
            f"{ROOT_PATTERN}'inputs/..'",
            id="absent_pattern_on_a_parent_of_the_root",
        ),
    ],
)
def test_a_check_reading_the_root_keeps_the_tool_from_loading(
    tmp_path: Path, probe: XmlToolSource, caplog: pytest.LogCaptureFixture, check: dict[str, Any], expected: str
) -> None:
    root = write_collection(tmp_path / "c", {LOCAL_PROBE: security_doc(QUOTE_LABEL, checks=[check])})
    with caplog.at_level(logging.ERROR, logger="galaxy.tool_util.patches"):
        assert refusal(load_db(root), probe) == refusal_line()
    assert any("is invalid, skipped" in r.getMessage() and expected in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("fragment", FRAGMENTS_WITH_A_DOCTYPE)
def test_a_fragment_with_a_doctype_keeps_the_tool_from_loading(
    tmp_path: Path, probe: XmlToolSource, caplog: pytest.LogCaptureFixture, fragment: str
) -> None:
    for where, (field, doc) in fragment_docs(fragment).items():
        root = write_collection(tmp_path / where, {LOCAL_PROBE: doc})
        caplog.clear()
        with caplog.at_level(logging.ERROR, logger="galaxy.tool_util.patches"):
            assert refusal(load_db(root), probe) == refusal_line(), where
        expected = f"{field} may not hold a DOCTYPE or entity declarations"
        assert any(
            "is invalid, skipped" in r.getMessage() and expected in r.getMessage() for r in caplog.records
        ), where


@pytest.mark.parametrize(
    "doc,what",
    [
        pytest.param(compat_doc(QUOTE_LABEL), "a compat file", id="compat"),
        pytest.param(
            compat_doc(QUOTE_LABEL, advisory={**ADVISORY, "kind": "security"}), "a compat file", id="compat_advisory"
        ),
        pytest.param(python2to3_doc(NE_OP), "a python2to3 file", id="python2to3"),
        pytest.param(
            security_doc(**ADVISORY_ONLY_NO_UPSTREAM, advisory=ADVISORY),
            "a security file without ops",
            id="advisory_only_security",
        ),
        pytest.param(
            compat_doc({**QUOTE_LABEL, "kind": "compat"}, {**NE_OP, "kind": "python2to3"}, kind="mixed"),
            "a mixed file without security ops",
            id="mixed_without_security_ops",
        ),
        pytest.param(
            compat_doc(
                {**QUOTE_LABEL, "kind": "compat"},
                {**NE_OP, "kind": "python2to3"},
                kind="mixed",
                advisory={**ADVISORY, "kind": "security"},
            ),
            "a mixed file without security ops",
            id="mixed_with_only_a_security_advisory",
        ),
    ],
)
def test_checks_on_a_file_without_security_ops_reject_it(doc: dict[str, Any], what: str) -> None:
    with pytest.raises(ValidationError, match=f"checks are only for .*, not {what}"):
        PatchFile.model_validate({**doc, "checks": [ABSENT_CHECK]})


def test_an_invalid_check_rejects_the_file_beside_droppable_metadata() -> None:
    doc = security_doc(QUOTE_LABEL, upstream=[{**UPSTREAM, "pr": "12"}], checks=[{"absent": {**ABSENT_BODY, "x": 1}}])
    with pytest.raises(ValidationError, match="x"):
        PatchFile.model_validate(doc)


@pytest.mark.parametrize(
    "doc,checks",
    [
        pytest.param(security_doc(QUOTE_LABEL), None, id="no_checks"),
        pytest.param(security_doc(QUOTE_LABEL, checks=[ABSENT_CHECK]), [ABSENT_CHECK], id="absent"),
        pytest.param(security_doc(QUOTE_LABEL, checks=[PRESENT_CHECK]), [PRESENT_CHECK], id="present"),
        pytest.param(
            security_doc(QUOTE_LABEL, checks=[{"absent": without(ABSENT_BODY, "pattern")}]),
            [{"absent": without(ABSENT_BODY, "pattern")}],
            id="absent_without_pattern",
        ),
        *[
            pytest.param(
                security_doc(QUOTE_LABEL, checks=[{"present": without(PRESENT_BODY, *keys)}]),
                [{"present": without(PRESENT_BODY, *keys)}],
                id=f"present_without_{'_and_'.join(keys)}",
            )
            for keys in (("within",), ("pattern",), ("within", "pattern"))
        ],
        # without a pattern, a check may select the tool root
        *[
            pytest.param(security_doc(QUOTE_LABEL, checks=[check]), [check], id=f"root_path_{kind}_without_pattern")
            for kind, check in (
                ("absent", {"absent": {**without(ABSENT_BODY, "pattern"), "path": "."}}),
                ("present", {"present": {**without(PRESENT_BODY, "within", "pattern"), "path": "."}}),
                ("present_within", {"present": {**without(PRESENT_BODY, "pattern"), "path": "."}}),
            )
        ],
        # under a within that selects elements below the root, "." reads each of them
        *[
            pytest.param(security_doc(QUOTE_LABEL, checks=[check]), [check], id=id)
            for id, check in (
                (
                    "pattern_on_the_within_element",
                    {"present": {**PRESENT_BODY, "within": ".//param[@name='label']/validator", "path": "."}},
                ),
                ("pattern_under_a_root_within", {"present": {**PRESENT_BODY, "within": "."}}),
            )
        ],
        pytest.param(security_doc(QUOTE_LABEL, checks=CHECKS), CHECKS, id="both_types"),
        pytest.param({**MIXED_SECURITY_AND_COMPAT, "checks": CHECKS}, CHECKS, id="mixed_with_security_ops"),
        pytest.param(
            mixed_python2to3_doc({**QUOTE_LABEL, "kind": "security"}, {**NE_OP, "kind": "python2to3"}, checks=CHECKS),
            CHECKS,
            id="mixed_security_python2to3",
        ),
        pytest.param(
            security_doc(QUOTE_LABEL, advisory={**ADVISORY, "code": "partial_fix"}, checks=CHECKS),
            CHECKS,
            id="ops_and_advisory",
        ),
    ],
)
def test_valid_checks_load_silently(doc: dict[str, Any], checks: list[dict[str, Any]] | None) -> None:
    patch = PatchFile.model_validate(doc)
    assert (patch.ignored, patch.dropped) == ([], [])
    loaded = None if patch.checks is None else [c.model_dump(exclude_unset=True) for c in patch.checks]
    assert loaded == checks


def test_check_patterns_are_compiled_once_when_the_file_is_validated() -> None:
    patch = PatchFile.model_validate(
        security_doc(
            QUOTE_LABEL,
            checks=[
                *CHECKS,
                {"present": without(PRESENT_BODY, "pattern")},
                {"absent": without(ABSENT_BODY, "pattern")},
            ],
        )
    )
    assert patch.checks is not None
    absent, present, no_pattern, absent_no_pattern = (c.body for c in patch.checks)
    assert isinstance(absent, AbsentCheck) and isinstance(absent_no_pattern, AbsentCheck)
    assert isinstance(present, PresentCheck) and isinstance(no_pattern, PresentCheck)
    assert absent.compiled is not None and absent.compiled.pattern == ABSENT_BODY["pattern"]
    assert absent.compiled is absent.compiled
    assert present.compiled is not None and present.compiled.pattern == PRESENT_BODY["pattern"]
    assert no_pattern.compiled is None and absent_no_pattern.compiled is None


# Authoring rules the collection's own lint checks; Galaxy doesn't act on what they cover.
@pytest.mark.parametrize(
    "doc",
    [
        pytest.param(security_doc(QUOTE_LABEL, reproducibility="rejects_inputs"), id="lowered_without_reason"),
        pytest.param(
            security_doc(QUOTE_LABEL, reproducibility="rejects_inputs", reproducibility_reason=" "), id="blank_reason"
        ),
        pytest.param(
            security_doc(
                {**QUOTE_LABEL, "kind": "security"},
                {**text_op("cat", "cat -"), "kind": "compat", "needed_from": "26.1"},
                kind="mixed",
                galaxy_change=GALAXY_CHANGE,
                upstream=[UPSTREAM],
            ),
            id="mixed_upstream_without_kind",
        ),
        pytest.param(compat_doc(QUOTE_LABEL, galaxy_change=None), id="compat_without_galaxy_change"),
        pytest.param(security_doc(QUOTE_LABEL, galaxy_change=GALAXY_CHANGE), id="security_file_galaxy_change"),
        pytest.param(python2to3_doc(NE_OP, galaxy_change=GALAXY_CHANGE), id="python2to3_file_galaxy_change"),
        pytest.param(
            compat_doc(QUOTE_LABEL, galaxy_change=[{"repo": "galaxyproject/galaxy"}]), id="galaxy_change_without_ref"
        ),
        pytest.param(
            compat_doc(QUOTE_LABEL, galaxy_change=[{**GALAXY_CHANGE[0], "commit": "0123456"}]),
            id="galaxy_change_with_pr_and_commit",
        ),
    ],
)
def test_authoring_rules_are_left_to_the_collection(doc: dict[str, Any]) -> None:
    assert PatchFile.model_validate(doc).ignored == []


@pytest.mark.parametrize(
    "doc,ignored",
    [
        pytest.param(security_doc(QUOTE_LABEL, surprise=1), ["surprise"], id="top_level"),
        # removed from the format; now unknown keys like any other
        pytest.param(security_doc(QUOTE_LABEL, upstream=[], authoring="hand"), ["authoring"], id="removed_authoring"),
        pytest.param(
            security_doc(QUOTE_LABEL, upstream=[], collection_fix=True, review_finding=True),
            ["collection_fix", "review_finding"],
            id="removed_collection_fix_and_review_finding",
        ),
        # the collection's lint reads param_model; Galaxy doesn't. checks are read, so a valid list isn't named
        pytest.param(security_doc(QUOTE_LABEL, param_model="unknown"), ["param_model"], id="param_model"),
        pytest.param(
            security_doc(QUOTE_LABEL, checks=CHECKS, param_model="unknown"),
            ["param_model"],
            id="checks_and_param_model",
        ),
        pytest.param(
            security_doc(QUOTE_LABEL, upstream=[UPSTREAM, {**UPSTREAM, "note": "x"}]),
            ["upstream[1].note"],
            id="upstream",
        ),
        pytest.param(
            compat_doc(QUOTE_LABEL, galaxy_change=[{**GALAXY_CHANGE[0], "title": "x"}]),
            ["galaxy_change[0].title"],
            id="galaxy_change",
        ),
        pytest.param(
            security_doc(QUOTE_LABEL, advisory={**ADVISORY, "severity": "high"}), ["advisory.severity"], id="advisory"
        ),
    ],
)
def test_unknown_metadata_keys_are_ignored_and_named(doc: dict[str, Any], ignored: list[str]) -> None:
    patch = PatchFile.model_validate(doc)
    assert patch.ignored == ignored
    assert patch.model_extra is None


@pytest.mark.parametrize(
    "advisory,field,read",
    [
        pytest.param({**ADVISORY, "action": "escalate"}, "action", "info", id="unknown_action"),
        # Galaxy generates enable_policy from site caps; a file's reads as info
        pytest.param({**ADVISORY, "action": "enable_policy"}, "action", "info", id="enable_policy_action"),
        pytest.param({**ADVISORY, "vulnerable": "partly"}, "vulnerable", "unknown", id="unknown_vulnerable"),
        pytest.param({**ADVISORY, "vulnerable": False}, "vulnerable", "unknown", id="vulnerable_false"),
    ],
)
def test_unknown_advisory_values_read_as_their_fallback(advisory: dict[str, Any], field: str, read: str) -> None:
    patch = PatchFile.model_validate(security_doc(**ADVISORY_ONLY_NO_UPSTREAM, advisory=advisory))
    assert patch.advisory is not None and getattr(patch.advisory, field) == read
    assert patch.ignored == [f"advisory.{field} {advisory[field]!r} (read as {read!r})"]


@pytest.mark.parametrize("value", ["already_applied", "skipped", ""])
def test_unknown_merge_state_reads_as_mismatch(value: str) -> None:
    patch = PatchFile.model_validate(security_doc(QUOTE_LABEL, upstream=[{**UPSTREAM, "merge_state": value}]))
    assert patch.upstream[0].merge_state == "mismatch"
    assert patch.ignored == [f"upstream[0].merge_state {value!r} (read as 'mismatch')"]


@pytest.mark.parametrize(
    "advisory",
    [
        pytest.param({**ADVISORY, "action": ["info"]}, id="action_list"),
        pytest.param({**ADVISORY, "action": True}, id="action_bool"),
        pytest.param({**ADVISORY, "vulnerable": ["unknown"]}, id="vulnerable_list"),
        pytest.param({**ADVISORY, "code": 1}, id="code_int"),
    ],
)
def test_wrongly_typed_advisory_values_still_reject_the_file(advisory: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        PatchFile.model_validate(security_doc(**ADVISORY_ONLY_NO_UPSTREAM, advisory=advisory))


def test_unknown_code_values_read_as_their_fallback() -> None:
    entry = {"level": "critical", "message": "m", "actions": ["upgrade", "escalate", "notify", "info"], "note": "x"}
    codes = CodesFile.model_validate({"format_version": 1, "codes": {"partial_fix": entry}, "aliases": {}})
    (read,) = codes.codes.values()
    assert (read.level, read.actions) == ("must_fix", ["upgrade", "info"])
    assert codes.ignored == [
        "aliases",
        "codes.partial_fix.note",
        "codes.partial_fix.level 'critical' (read as 'must_fix')",
        "codes.partial_fix.actions[1] 'escalate' (read as 'info')",
        "codes.partial_fix.actions[2] 'notify' (read as 'info')",
    ]


@pytest.mark.parametrize(
    "doc",
    [
        pytest.param({"replace_text": {**QUOTE_LABEL["replace_text"], "note": "x"}}, id="op_body"),
        pytest.param({**QUOTE_LABEL, "note": "x"}, id="beside_op_type"),
    ],
)
def test_unknown_key_in_an_op_rejects_a_file_that_also_has_unknown_metadata(doc: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match="note"):
        PatchFile.model_validate(security_doc(doc, surprise=1))


@pytest.mark.parametrize(
    "doc",
    [
        pytest.param(
            security_doc(
                text_op("Old help.", "New help.", path="help"),
                reproducibility="identical",
                reproducibility_reason="help text only",
            ),
            id="help",
        ),
        pytest.param(
            security_doc(
                {
                    "replace_element": {
                        "path": "requirements/requirement",
                        "old": '<requirement type="package">a</requirement>',
                        "new": '<requirement type="package" version="2">a</requirement>',
                        "occurrences": 1,
                    }
                },
                reproducibility="ordinary_inputs",
                changes_dependencies=True,
            ),
            id="dependencies",
        ),
        pytest.param(
            security_doc(
                {
                    "add_element": {
                        "parent": ".//param[@name='label']",
                        "new": '<validator type="regex">[a-z]+</validator>',
                        "occurrences": 1,
                    }
                },
                reproducibility="rejects_inputs",
            ),
            id="validator_proposes_rejects_inputs",
        ),
        pytest.param(security_doc(QUOTE_LABEL, advisory={**ADVISORY, "code": "partial_fix"}), id="ops_and_advisory"),
        pytest.param(
            security_doc(QUOTE_LABEL, reproducibility="rejects_inputs", reproducibility_reason="reviewed"),
            id="lowered_with_reason",
        ),
        pytest.param(
            security_doc(
                {**QUOTE_LABEL, "kind": "security"},
                {**text_op("cat", "cat -"), "kind": "compat"},
                kind="mixed",
                needed_from="26.1",
                galaxy_change=GALAXY_CHANGE,
                upstream=[{**UPSTREAM, "kind": "security"}],
            ),
            id="mixed",
        ),
        pytest.param(security_doc(QUOTE_LABEL), id="security_builder"),
        pytest.param(compat_doc(QUOTE_LABEL), id="compat_builder"),
        pytest.param(
            compat_doc(
                QUOTE_LABEL, advisory={**ADVISORY, "kind": "security"}, upstream=[{**UPSTREAM, "kind": "security"}]
            ),
            id="compat_with_security_advisory",
        ),
        pytest.param(
            compat_doc(
                {
                    "remove_element": {
                        "path": "tests/test",
                        "old": '<test><param name="a" value="1"/></test>',
                        "occurrences": 1,
                    }
                }
            ),
            id="remove_element",
        ),
        pytest.param(python2to3_doc(NE_OP), id="python2to3"),
        pytest.param(python2to3_doc({**NE_OP, "kind": "python2to3"}), id="python2to3_op_kind"),
        pytest.param(
            python2to3_doc(text_op("#if $a <> 1", "#if $a != 1", path="configfiles/configfile[@name='script']")),
            id="python2to3_configfile",
        ),
        pytest.param(
            python2to3_doc(NE_OP, upstream=[{**UPSTREAM, "kind": "python2to3"}]), id="python2to3_with_upstream_pr"
        ),
        pytest.param(
            mixed_python2to3_doc({**QUOTE_LABEL, "kind": "security"}, {**NE_OP, "kind": "python2to3"}),
            id="mixed_security_python2to3",
        ),
        pytest.param(
            compat_doc(
                {**QUOTE_LABEL, "kind": "compat"},
                {**NE_OP, "kind": "python2to3"},
                kind="mixed",
            ),
            id="mixed_compat_python2to3",
        ),
        *[
            pytest.param(security_doc(QUOTE_LABEL, upstream=[{**UPSTREAM, **fields}]), id=f"upstream_{name}")
            for name, fields in UPSTREAM_PROVENANCE_CASES.items()
        ],
        pytest.param(security_doc(QUOTE_LABEL, provenance=PROVENANCE), id="provenance_nested"),
        pytest.param(security_doc(QUOTE_LABEL, provenance={}), id="provenance_empty"),
        pytest.param(
            security_doc(**ADVISORY_ONLY_NO_UPSTREAM, advisory=ADVISORY, provenance=PROVENANCE),
            id="advisory_only_provenance",
        ),
        pytest.param(
            compat_doc(QUOTE_LABEL, upstream=[{**UPSTREAM, **UPSTREAM_PROVENANCE}], provenance=PROVENANCE),
            id="compat_with_every_provenance_field",
        ),
    ],
)
def test_valid_patch_files_load(doc: dict[str, Any]) -> None:
    PatchFile.model_validate(doc)


def test_provenance_fields_are_kept_on_the_model() -> None:
    doc = security_doc(QUOTE_LABEL, upstream=[{**UPSTREAM, **UPSTREAM_PROVENANCE}], provenance=PROVENANCE)
    patch = PatchFile.model_validate(doc)
    assert patch.upstream[0].model_dump(include=set(UPSTREAM_PROVENANCE)) == UPSTREAM_PROVENANCE
    assert patch.provenance == PROVENANCE


# --- scalar types and null values ---

Loc = tuple[Any, ...]


def with_value(doc: dict[str, Any], loc: Loc, value: Any) -> dict[str, Any]:
    """A copy of ``doc`` with ``value`` at ``loc`` (a pydantic error location)."""
    doc = copy.deepcopy(doc)
    parent: Any = doc
    for part in loc[:-1]:
        parent = parent[part]
    parent[loc[-1]] = value
    return doc


def error_locs(error: ValidationError) -> list[Loc]:
    return [e["loc"] for e in error.errors()]


ADVISORY_FILE = security_doc(QUOTE_LABEL, advisory=ADVISORY)
GALAXY_CHANGE_FILE = compat_doc(QUOTE_LABEL)


# Values of the wrong type that make the file invalid, whatever the pydantic version.
@pytest.mark.parametrize(
    "doc,loc,value",
    [
        pytest.param(ADVISORY_FILE, ("format_version",), "1", id="format_version_string"),
        pytest.param(ADVISORY_FILE, ("kind",), 1, id="kind_int"),
        pytest.param(ADVISORY_FILE, ("kind",), True, id="kind_bool"),
        pytest.param(ADVISORY_FILE, ("kind",), b"security", id="kind_bytes"),
        pytest.param(ADVISORY_FILE, ("reproducibility",), 1, id="reproducibility_int"),
        pytest.param(ADVISORY_FILE, ("reproducibility_doc",), 1, id="reproducibility_doc_int"),
        pytest.param(ADVISORY_FILE, ("changes_dependencies",), 1, id="changes_dependencies_int"),
        pytest.param(ADVISORY_FILE, ("changes_dependencies",), "true", id="changes_dependencies_string"),
        pytest.param(ADVISORY_FILE, ("ops", 0, "kind"), True, id="op_kind_bool"),
        pytest.param(ADVISORY_FILE, ("ops", 0, "replace_text", "path"), 1, id="op_path_int"),
        pytest.param(ADVISORY_FILE, ("advisory", "vulnerable"), 0, id="vulnerable_zero"),
        pytest.param(ADVISORY_FILE, ("advisory", "kind"), 1, id="advisory_kind_int"),
        pytest.param(ADVISORY_FILE, ("advisory", "fixed_in"), 2, id="advisory_fixed_in_int"),
        pytest.param(GALAXY_CHANGE_FILE, ("ops", 0, "needed_from"), 26.1, id="op_needed_from_float"),
    ],
)
def test_wrongly_typed_values_reject_the_file(doc: dict[str, Any], loc: Loc, value: Any) -> None:
    with pytest.raises(ValidationError) as e:
        PatchFile.model_validate(with_value(doc, loc, value))
    assert error_locs(e.value) == [loc]


# Wrongly typed metadata: the entry is left out, the rest of the file loads.
@pytest.mark.parametrize(
    "doc,loc,value,dropped",
    [
        pytest.param(
            ADVISORY_FILE,
            ("upstream", 0, "subset"),
            1,
            "upstream[0] dropped (subset: Input should be a valid boolean)",
            id="subset_int",
        ),
        pytest.param(
            ADVISORY_FILE,
            ("upstream", 0, "pr"),
            True,
            "upstream[0] dropped (pr: Input should be a valid integer)",
            id="pr_bool",
        ),
        pytest.param(
            ADVISORY_FILE,
            ("upstream", 0, "kind"),
            b"security",
            "upstream[0] dropped (kind: Input should be 'python2to3', 'security' or 'compat')",
            id="upstream_kind_bytes",
        ),
        pytest.param(
            GALAXY_CHANGE_FILE,
            ("galaxy_change", 0, "pr"),
            1.0,
            "galaxy_change[0] dropped (pr: Input should be a valid integer)",
            id="galaxy_change_pr_float",
        ),
        # required keys too
        pytest.param(
            ADVISORY_FILE,
            ("upstream", 0, "repo"),
            5,
            "upstream[0] dropped (repo: Input should be a valid string)",
            id="upstream_repo_int",
        ),
        pytest.param(
            ADVISORY_FILE,
            ("upstream", 0, "merge_commit"),
            True,
            "upstream[0] dropped (merge_commit: Input should be a valid string)",
            id="upstream_merge_commit_bool",
        ),
        pytest.param(
            GALAXY_CHANGE_FILE,
            ("galaxy_change", 0, "repo"),
            ["galaxyproject/galaxy"],
            "galaxy_change[0] dropped (repo: Input should be a valid string)",
            id="galaxy_change_repo_list",
        ),
    ],
)
def test_wrongly_typed_metadata_values_are_dropped(doc: dict[str, Any], loc: Loc, value: Any, dropped: str) -> None:
    patch = PatchFile.model_validate(with_value(doc, loc, value))
    assert patch.dropped == [dropped]


# An entry with several wrongly typed values is left out once, naming each.
def test_an_entry_with_several_wrongly_typed_values_is_left_out_once() -> None:
    patch = PatchFile.model_validate(
        security_doc(QUOTE_LABEL, upstream=[{**UPSTREAM, "repo": 5, "pr": True}, UPSTREAM])
    )
    assert patch.dropped == [
        "upstream[0] dropped (repo: Input should be a valid string; pr: Input should be a valid integer)"
    ]
    assert patch.upstream == [UpstreamRef.model_validate(UPSTREAM)]


@pytest.mark.parametrize("value", ["true", "True", "yes"])
def test_a_vulnerable_string_reads_as_unknown(value: str) -> None:
    patch = PatchFile.model_validate(with_value(ADVISORY_FILE, ("advisory", "vulnerable"), value))
    assert patch.advisory is not None and patch.advisory.vulnerable == "unknown"
    assert patch.ignored == [f"advisory.vulnerable {value!r} (read as 'unknown')"]


# A number equal to true, or a boolean or float equal to 1, is still of the wrong type. pydantic's literal validation
# would take them (vulnerable on every release, format_version on recent ones).
@pytest.mark.parametrize(
    "loc,value,message",
    [
        *[
            pytest.param(("advisory", "vulnerable"), v, "Input should be True or 'unknown'", id=f"vulnerable_{v!r}")
            for v in (1, 1.0)
        ],
        *[pytest.param(("format_version",), v, "Input should be 1", id=f"format_version_{v!r}") for v in (True, 1.0)],
    ],
)
def test_a_value_equal_to_a_literal_but_of_another_type_rejects_the_file(loc: Loc, value: Any, message: str) -> None:
    with pytest.raises(ValidationError) as e:
        PatchFile.model_validate(with_value(ADVISORY_FILE, loc, value))
    assert [(x["loc"], x["type"], x["msg"]) for x in e.value.errors()] == [(loc, "literal_error", message)]


@pytest.mark.parametrize("value", [True, 1.0])
def test_a_codes_file_format_version_of_another_type_is_refused(value: Any) -> None:
    with pytest.raises(ValidationError, match="Input should be 1"):
        CodesFile.model_validate({"format_version": value, "codes": {}})


def test_a_vulnerable_number_keeps_the_tool_from_loading(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    doc = with_value(ADVISORY_FILE, ("advisory", "vulnerable"), 1)
    with caplog.at_level(logging.ERROR, logger="galaxy.tool_util.patches"):
        db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: doc}))
        assert refusal(db, write_tool(tmp_path / "tools" / "probe.xml")) == refusal_line()
    (error,) = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert error.startswith(f"tool patches: test-patches: patches/{LOCAL_PROBE} is invalid, skipped: ")
    assert "advisory.vulnerable\n  Input should be True or 'unknown' [type=literal_error, input_value=1," in error


ADD_ELEMENT_FILE = security_doc(
    {"add_element": {"parent": "inputs", "new": '<param name="z" type="text"/>', "occurrences": 1}}
)


# Keys Galaxy requires: a null makes the file invalid where it is, in metadata too, where a wrongly typed value would
# be left out with its entry. A key read with a fallback doesn't read a null as an unknown value.
@pytest.mark.parametrize(
    "doc,loc",
    [
        pytest.param(ADVISORY_FILE, ("format_version",), id="format_version"),
        pytest.param(ADVISORY_FILE, ("kind",), id="kind"),
        pytest.param(ADVISORY_FILE, ("ops", 0, "replace_text", "path"), id="op_path"),
        pytest.param(ADVISORY_FILE, ("ops", 0, "replace_text", "occurrences"), id="occurrences"),
        pytest.param(ADD_ELEMENT_FILE, ("ops", 0, "add_element", "parent"), id="op_parent"),
        pytest.param(ADVISORY_FILE, ("advisory", "vulnerable"), id="vulnerable"),
        pytest.param(ADVISORY_FILE, ("advisory", "action"), id="advisory_action"),
        pytest.param(ADVISORY_FILE, ("advisory", "code"), id="advisory_code"),
        pytest.param(security_doc(QUOTE_LABEL, checks=CHECKS), ("checks", 0, "absent", "reason"), id="check_reason"),
        pytest.param(security_doc(QUOTE_LABEL, checks=CHECKS), ("checks", 1, "present", "path"), id="check_path"),
        pytest.param(
            security_doc(QUOTE_LABEL, script_sha256={"path": "run.py", "sha256": "0" * 64}),
            ("script_sha256", "sha256"),
            id="script_sha256",
        ),
        *[
            pytest.param(ADVISORY_FILE, ("upstream", 0, key), id=f"upstream_{key}")
            for key in ("repo", "pr", "merge_commit")
        ],
        pytest.param(GALAXY_CHANGE_FILE, ("galaxy_change", 0, "repo"), id="galaxy_change_repo"),
    ],
)
def test_a_null_required_value_rejects_the_file(doc: dict[str, Any], loc: Loc) -> None:
    with pytest.raises(ValidationError) as e:
        PatchFile.model_validate(with_value(doc, loc, None))
    assert [(x["loc"], x["type"], x["msg"]) for x in e.value.errors()] == [(loc, "null_value", NULL_REQUIRED_MESSAGE)]


# A null on a required key isn't hidden by a wrongly typed value that would be left out on its own, in the same entry
# or another: the file is invalid and names both.
@pytest.mark.parametrize(
    "upstream,errors",
    [
        pytest.param(
            [{**UPSTREAM, "repo": None, "pr": True}],
            [(("upstream", 0, "repo"), "null_value"), (("upstream", 0, "pr"), "int_type")],
            id="same_entry",
        ),
        pytest.param(
            [{**UPSTREAM, "pr": True}, {**UPSTREAM, "merge_commit": None}],
            [(("upstream", 0, "pr"), "int_type"), (("upstream", 1, "merge_commit"), "null_value")],
            id="other_entry",
        ),
    ],
)
def test_a_null_required_value_beside_a_wrongly_typed_value_rejects_the_file(
    upstream: list[dict[str, Any]], errors: list[tuple[Loc, str]]
) -> None:
    with pytest.raises(ValidationError) as e:
        PatchFile.model_validate(security_doc(QUOTE_LABEL, upstream=upstream))
    assert [(x["loc"], x["type"]) for x in e.value.errors()] == errors


NEEDED_FROM_ON_THE_OP = compat_doc({**QUOTE_LABEL, "needed_from": "26.1"}, needed_from=None)
# Optional keys, each left out of a file that loads: (the file, the key's location).
OPTIONAL_KEYS = [
    pytest.param(ADVISORY_FILE, ("ops", 0, "kind"), id="op_kind"),
    pytest.param(ADVISORY_FILE, ("ops", 0, "replace_element"), id="op_type"),
    pytest.param(GALAXY_CHANGE_FILE, ("ops", 0, "needed_from"), id="op_needed_from"),
    pytest.param(ADD_ELEMENT_FILE, ("ops", 0, "add_element", "position"), id="op_position"),
    pytest.param(NEEDED_FROM_ON_THE_OP, ("needed_from",), id="needed_from"),
    pytest.param(ADVISORY_FILE, ("galaxy_change",), id="galaxy_change"),
    pytest.param(ADVISORY_FILE, ("upstream",), id="upstream"),
    pytest.param(ADVISORY_FILE, ("reproducibility_reason",), id="reproducibility_reason"),
    pytest.param(ADVISORY_FILE, ("changes_dependencies",), id="changes_dependencies"),
    pytest.param(ADVISORY_FILE, ("fixes",), id="fixes"),
    pytest.param(ADVISORY_FILE, ("script_sha256",), id="script_sha256"),
    pytest.param(ADVISORY_FILE, ("checks",), id="checks"),
    pytest.param(ADVISORY_FILE, ("provenance",), id="provenance"),
    pytest.param(security_doc(QUOTE_LABEL), ("advisory",), id="advisory"),
    pytest.param(REVIEW_FINDING, ("ops",), id="ops"),
    pytest.param(REVIEW_FINDING, ("reproducibility",), id="reproducibility"),
    pytest.param(REVIEW_FINDING, ("reproducibility_doc",), id="reproducibility_doc"),
    pytest.param(ADVISORY_FILE, ("advisory", "kind"), id="advisory_kind"),
    pytest.param(ADVISORY_FILE, ("advisory", "expanded_sha256"), id="advisory_expanded_sha256"),
    pytest.param(security_doc(QUOTE_LABEL, checks=[ABSENT_CHECK]), ("checks", 0, "present"), id="check_type"),
    pytest.param(
        security_doc(QUOTE_LABEL, checks=[{"absent": without(ABSENT_BODY, "pattern")}]),
        ("checks", 0, "absent", "pattern"),
        id="check_pattern",
    ),
    pytest.param(
        security_doc(QUOTE_LABEL, checks=[{"present": without(PRESENT_BODY, "within")}]),
        ("checks", 0, "present", "within"),
        id="check_within",
    ),
    *[
        pytest.param(ADVISORY_FILE, ("upstream", 0, key), id=f"upstream_{key}")
        for key in ("kind", "subset", "merge_state", "dropped", "variant")
    ],
    pytest.param(GALAXY_CHANGE_FILE, ("galaxy_change", 0, "commit"), id="galaxy_change_commit"),
]


def without_key(doc: dict[str, Any], loc: Loc) -> dict[str, Any]:
    doc = copy.deepcopy(doc)
    parent: Any = doc
    for part in loc[:-1]:
        parent = parent[part]
    parent.pop(loc[-1], None)
    return doc


@pytest.mark.parametrize("doc,loc", OPTIONAL_KEYS)
def test_leaving_out_an_optional_key_loads(doc: dict[str, Any], loc: Loc) -> None:
    patch = PatchFile.model_validate(without_key(doc, loc))
    assert (patch.ignored, patch.dropped) == ([], [])


# The same keys given null: the file is invalid, metadata (upstream, galaxy_change, provenance...) included.
@pytest.mark.parametrize("doc,loc", OPTIONAL_KEYS)
def test_an_explicit_null_rejects_the_file(doc: dict[str, Any], loc: Loc) -> None:
    with pytest.raises(ValidationError) as e:
        PatchFile.model_validate(with_value(doc, loc, None))
    assert [(x["loc"], x["type"], x["msg"]) for x in e.value.errors()] == [
        (loc, "null_value", "Input is null; leave the key out")
    ]


def test_every_explicit_null_is_named() -> None:
    doc = with_value(with_value(ADVISORY_FILE, ("upstream", 0, "kind"), None), ("ops", 0, "kind"), None)
    with pytest.raises(ValidationError) as e:
        PatchFile.model_validate(with_value(doc, ("advisory", "kind"), None))
    assert error_locs(e.value) == [("upstream", 0, "kind"), ("ops", 0, "kind"), ("advisory", "kind")]


@pytest.mark.parametrize(
    "doc,ignored",
    [
        # what Galaxy doesn't read may be null: an unknown key, and the contents of provenance and fixes
        pytest.param({**security_doc(QUOTE_LABEL), "surprise": None}, ["surprise"], id="unknown_key"),
        pytest.param(
            security_doc(QUOTE_LABEL, advisory={**ADVISORY, "severity": None}),
            ["advisory.severity"],
            id="unknown_advisory_key",
        ),
        pytest.param(security_doc(QUOTE_LABEL, provenance={"authored_against": None}), [], id="provenance_contents"),
        pytest.param(security_doc(QUOTE_LABEL, fixes=[None, {"rule": None}]), [], id="fixes_contents"),
        pytest.param(
            security_doc(QUOTE_LABEL, provenance={"reviews": [None, {"by": None}], "notes": {"a": None}}),
            [],
            id="provenance_nested_contents",
        ),
        pytest.param(security_doc(QUOTE_LABEL, fixes={"rules": [None]}), [], id="fixes_nested_contents"),
    ],
)
def test_a_null_where_galaxy_reads_nothing_loads(doc: dict[str, Any], ignored: list[str]) -> None:
    patch = PatchFile.model_validate(doc)
    assert (patch.ignored, patch.dropped) == (ignored, [])


# The load log, with each null message written out word for word (NULL_REQUIRED_MESSAGE's wording is pinned here).
@pytest.mark.parametrize(
    "doc,shown",
    [
        pytest.param(
            with_value(ADVISORY_FILE, ("upstream", 0, "dropped"), None),
            "upstream.0.dropped\n  Input is null; leave the key out [type=null_value, input_value=None,",
            id="key",
        ),
        pytest.param(
            security_doc(QUOTE_LABEL, upstream=[UPSTREAM, None]),
            "upstream.1\n  Input is null; leave the entry out [type=null_value, input_value=None,",
            id="entry",
        ),
        pytest.param(
            with_value(ADVISORY_FILE, ("upstream", 0, "repo"), None),
            "upstream.0.repo\n  Input is null; give the key a value [type=null_value, input_value=None,",
            id="required_key",
        ),
    ],
)
def test_a_null_in_metadata_keeps_the_tool_from_loading(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, doc: dict[str, Any], shown: str
) -> None:
    with caplog.at_level(logging.ERROR, logger="galaxy.tool_util.patches"):
        db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: doc}))
        assert refusal(db, write_tool(tmp_path / "tools" / "probe.xml")) == refusal_line()
    (error,) = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert error.startswith(f"tool patches: test-patches: patches/{LOCAL_PROBE} is invalid, skipped: ")
    assert shown in error


# A code's url is null when it has no link: the one null Galaxy reads.
def test_a_code_without_a_url_says_so_with_null() -> None:
    entry = {"level": "info", "message": "m", "url": None, "actions": ["info"]}
    codes = CodesFile.model_validate({"format_version": 1, "codes": {"partial_fix": entry}})
    assert codes.codes["partial_fix"].url is None
    assert (codes.ignored, codes.dropped) == ([], [])


CODE_ENTRY = {"level": "info", "message": "m", "url": None, "actions": ["info"]}


# The same in codes.yml: the file is unusable, where a wrongly typed value leaves out only its code.
@pytest.mark.parametrize("key", ["level", "message", "actions"])
def test_a_null_required_value_of_a_code_rejects_the_codes_file(key: str) -> None:
    codes = {"partial_fix": {**CODE_ENTRY, key: None}, "other": CODE_ENTRY}
    with pytest.raises(ValidationError) as e:
        CodesFile.model_validate({"format_version": 1, "codes": codes})
    assert [(x["loc"], x["type"], x["msg"]) for x in e.value.errors()] == [
        (("codes", "partial_fix", key), "null_value", NULL_REQUIRED_MESSAGE)
    ]


@pytest.mark.parametrize("key", ["format_version", "codes"])
def test_a_null_required_key_of_a_codes_file_rejects_it(key: str) -> None:
    with pytest.raises(ValidationError) as e:
        CodesFile.model_validate({"format_version": 1, "codes": {}, key: None})
    assert [(x["loc"], x["type"], x["msg"]) for x in e.value.errors()] == [
        ((key,), "null_value", NULL_REQUIRED_MESSAGE)
    ]


def test_a_null_required_value_of_a_code_beside_a_wrongly_typed_code_rejects_the_codes_file() -> None:
    codes = {"broken": {**CODE_ENTRY, "message": 1}, "partial_fix": {**CODE_ENTRY, "level": None}}
    with pytest.raises(ValidationError) as e:
        CodesFile.model_validate({"format_version": 1, "codes": codes})
    assert [(x["loc"], x["type"]) for x in e.value.errors()] == [
        (("codes", "broken", "message"), "string_type"),
        (("codes", "partial_fix", "level"), "null_value"),
    ]


NOT_AN_ACTION = "Input should be 'upgrade', 'update_revision', 'info' or 'enable_policy'"


# A wrongly typed entry of a metadata list or of codes.yml's codes is left out, and the rest of the file loads.
@pytest.mark.parametrize(
    "doc,dropped",
    [
        pytest.param(
            security_doc(QUOTE_LABEL, upstream=[UPSTREAM, 5]),
            ["upstream[1] dropped (Input should be a valid dictionary or instance of UpstreamRef)"],
            id="upstream",
        ),
        pytest.param(
            compat_doc(QUOTE_LABEL, galaxy_change=["galaxyproject/galaxy", *GALAXY_CHANGE]),
            ["galaxy_change[0] dropped (Input should be a valid dictionary or instance of GalaxyChange)"],
            id="galaxy_change",
        ),
    ],
)
def test_a_wrongly_typed_entry_of_a_metadata_list_is_left_out(doc: dict[str, Any], dropped: list[str]) -> None:
    patch = PatchFile.model_validate(doc)
    assert patch.dropped == dropped
    assert len(patch.upstream) + len(patch.galaxy_change or []) == 1


@pytest.mark.parametrize(
    "entry,dropped",
    [
        pytest.param(
            5, "codes.broken dropped (Input should be a valid dictionary or instance of CodeEntry)", id="code"
        ),
        pytest.param(
            {**CODE_ENTRY, "actions": ["info", 5]},
            "codes.broken dropped (actions[1]: Input should be 'upgrade', 'update_revision', 'info' or 'enable_policy')",
            id="action",
        ),
        # an action is named at its index as written, values read twice or not
        pytest.param(
            {**CODE_ENTRY, "actions": ["zzz", "info", 5]},
            f"codes.broken dropped (actions[2]: {NOT_AN_ACTION})",
            id="action_after_a_value_read_twice",
        ),
        pytest.param(
            {**CODE_ENTRY, "actions": [5, "info", "info", 6]},
            f"codes.broken dropped (actions[0]: {NOT_AN_ACTION}; actions[3]: {NOT_AN_ACTION})",
            id="actions_around_a_value_written_twice",
        ),
    ],
)
def test_a_wrongly_typed_code_is_left_out(entry: Any, dropped: str) -> None:
    codes = CodesFile.model_validate({"format_version": 1, "codes": {"broken": entry, "partial_fix": CODE_ENTRY}})
    assert list(codes.codes) == ["partial_fix"]
    assert codes.dropped == [dropped]


# A code lists each action once, in the order first written, unknown values counting as what they read as.
@pytest.mark.parametrize(
    "actions,read",
    [
        pytest.param(["info"], ["info"], id="single"),
        pytest.param(["info", "upgrade", "info"], ["info", "upgrade"], id="repeated"),
        pytest.param(["escalate", "upgrade", "notify", "info"], ["info", "upgrade"], id="unknown_values_read_alike"),
        pytest.param(
            ["upgrade", "update_revision", "upgrade", "enable_policy", "update_revision"],
            ["upgrade", "update_revision", "enable_policy"],
            id="several_repeated",
        ),
    ],
)
def test_a_code_lists_each_action_once_in_the_order_written(actions: list[str], read: list[str]) -> None:
    codes = CodesFile.model_validate(
        {"format_version": 1, "codes": {"partial_fix": {**CODE_ENTRY, "actions": actions}}}
    )
    assert codes.codes["partial_fix"].actions == read
    assert codes.dropped == []


@pytest.mark.parametrize(
    "doc,loc",
    [
        pytest.param({**security_doc(QUOTE_LABEL), "ops": [QUOTE_LABEL, QUOTE_LABEL, None]}, ("ops", 2), id="ops"),
        pytest.param(security_doc(QUOTE_LABEL, checks=[None, *CHECKS]), ("checks", 0), id="checks"),
    ],
)
def test_a_null_op_or_check_rejects_the_file(doc: dict[str, Any], loc: Loc) -> None:
    with pytest.raises(ValidationError) as e:
        PatchFile.model_validate(doc)
    assert error_locs(e.value) == [loc]


# An empty file is null as a whole: a value of the wrong type.
@pytest.mark.parametrize("model", [PatchFile, CodesFile])
def test_an_empty_file_is_refused_as_not_a_mapping(model: Any) -> None:
    with pytest.raises(ValidationError) as e:
        model.model_validate(None)
    assert [(x["loc"], x["type"]) for x in e.value.errors()] == [((), "model_type")]


NULL_ENTRY = "Input is null; leave the entry out"


def codes_file(codes: dict[str, Any]) -> dict[str, Any]:
    return {"format_version": 1, "codes": codes}


# A null entry of a list or of codes.yml's codes makes the file invalid where it is, metadata and strict lists alike;
# it isn't left out like a wrongly typed entry.
@pytest.mark.parametrize(
    "model,doc,loc",
    [
        pytest.param(PatchFile, security_doc(QUOTE_LABEL, upstream=[UPSTREAM, None]), ("upstream", 1), id="upstream"),
        pytest.param(PatchFile, security_doc(QUOTE_LABEL, upstream=[None]), ("upstream", 0), id="upstream_only_entry"),
        pytest.param(
            PatchFile,
            compat_doc(QUOTE_LABEL, galaxy_change=[None, *GALAXY_CHANGE]),
            ("galaxy_change", 0),
            id="galaxy_change",
        ),
        pytest.param(
            PatchFile,
            compat_doc(QUOTE_LABEL, galaxy_change=[None]),
            ("galaxy_change", 0),
            id="galaxy_change_only_entry",
        ),
        pytest.param(PatchFile, {**security_doc(QUOTE_LABEL), "ops": [QUOTE_LABEL, None]}, ("ops", 1), id="ops"),
        pytest.param(PatchFile, security_doc(QUOTE_LABEL, checks=[None, *CHECKS]), ("checks", 0), id="checks"),
        pytest.param(CodesFile, codes_file({"partial_fix": CODE_ENTRY, "other": None}), ("codes", "other"), id="codes"),
        pytest.param(
            CodesFile,
            codes_file({"partial_fix": {**CODE_ENTRY, "actions": ["upgrade", None]}}),
            ("codes", "partial_fix", "actions", 1),
            id="code_actions",
        ),
        # unknown actions still read as their fallback, and a value read twice keeps its place, so the null keeps
        # its index
        pytest.param(
            CodesFile,
            codes_file({"partial_fix": {**CODE_ENTRY, "actions": ["escalate", "notify", None]}}),
            ("codes", "partial_fix", "actions", 2),
            id="code_actions_after_unknown_values",
        ),
        pytest.param(
            CodesFile,
            codes_file({"partial_fix": {**CODE_ENTRY, "actions": ["info", "info", None]}}),
            ("codes", "partial_fix", "actions", 2),
            id="code_actions_after_a_value_written_twice",
        ),
    ],
)
def test_a_null_entry_rejects_the_file_where_it_is(model: Any, doc: dict[str, Any], loc: Loc) -> None:
    with pytest.raises(ValidationError) as e:
        model.model_validate(doc)
    assert [(x["loc"], x["type"], x["msg"]) for x in e.value.errors()] == [(loc, "null_value", NULL_ENTRY)]


def test_every_null_entry_and_key_is_named() -> None:
    doc = security_doc(
        upstream=[None, {**UPSTREAM, "repo": None, "subset": None}, None],
        galaxy_change=[None, {"repo": None}],
        ops=[{**QUOTE_LABEL, "kind": None}, None],
        advisory={**ADVISORY, "code": None, "kind": None},
    )
    # security_doc leaves out keys given None
    doc["format_version"] = None
    with pytest.raises(ValidationError) as e:
        PatchFile.model_validate(doc)
    assert [(x["loc"], x["msg"]) for x in e.value.errors()] == [
        (("format_version",), NULL_REQUIRED_MESSAGE),
        (("upstream", 0), NULL_ENTRY),
        (("upstream", 1, "repo"), NULL_REQUIRED_MESSAGE),
        (("upstream", 1, "subset"), "Input is null; leave the key out"),
        (("upstream", 2), NULL_ENTRY),
        (("galaxy_change", 0), NULL_ENTRY),
        (("galaxy_change", 1, "repo"), NULL_REQUIRED_MESSAGE),
        (("ops", 0, "kind"), "Input is null; leave the key out"),
        (("ops", 1), NULL_ENTRY),
        (("advisory", "code"), NULL_REQUIRED_MESSAGE),
        (("advisory", "kind"), "Input is null; leave the key out"),
    ]


def test_every_null_code_and_action_is_named() -> None:
    codes = codes_file(
        {"a": None, "partial_fix": {**CODE_ENTRY, "level": None, "actions": [None, "info", None]}, "b": None}
    )
    with pytest.raises(ValidationError) as e:
        CodesFile.model_validate(codes)
    assert error_locs(e.value) == [
        ("codes", "a"),
        ("codes", "partial_fix", "level"),
        ("codes", "partial_fix", "actions", 0),
        ("codes", "partial_fix", "actions", 2),
        ("codes", "b"),
    ]
    assert {x["type"] for x in e.value.errors()} == {"null_value"}


# A null action and a wrongly typed one after a value read twice are both named at their indexes as written.
def test_a_null_and_a_wrongly_typed_action_are_named_where_they_are() -> None:
    codes = codes_file({"partial_fix": {**CODE_ENTRY, "actions": ["zzz", "info", 5, None]}})
    with pytest.raises(ValidationError) as e:
        CodesFile.model_validate(codes)
    assert [(x["loc"], x["type"]) for x in e.value.errors()] == [
        (("codes", "partial_fix", "actions", 2), "literal_error"),
        (("codes", "partial_fix", "actions", 3), "null_value"),
    ]


# Metadata that would be left out on its own doesn't hide a null entry: the file is invalid and names both.
def test_a_null_entry_beside_a_wrongly_typed_entry_rejects_the_file() -> None:
    with pytest.raises(ValidationError) as e:
        PatchFile.model_validate(security_doc(QUOTE_LABEL, upstream=[5], galaxy_change=[None]))
    assert [(x["loc"], x["type"]) for x in e.value.errors()] == [
        (("upstream", 0), "model_type"),
        (("galaxy_change", 0), "null_value"),
    ]


def entry_fields(model: Any) -> dict[str, Any]:
    """``model``'s list and mapping fields whose entries are validated (not ``Any``, as provenance's): each name and
    its list or mapping type."""
    found = {}
    for name, field in model.model_fields.items():
        annotation = field.annotation
        if get_origin(annotation) in (Union, UnionType):
            (annotation,) = [a for a in get_args(annotation) if a is not type(None)]
        if get_origin(annotation) in (list, dict) and get_args(annotation)[-1] is not Any:
            found[name] = annotation
    return found


def format_models(model: Any = FormatModel) -> list[Any]:
    return [model, *(m for sub in model.__subclasses__() for m in format_models(sub))]


# Every list and entry mapping of the format models refuses a null entry, so a new one can't leave it out.
def test_every_list_and_mapping_of_the_format_models_refuses_a_null_entry() -> None:
    fields = {(m.__name__, name): t for m in format_models() for name, t in entry_fields(m).items()}
    assert sorted(fields) == [
        ("CodeEntry", "actions"),
        ("CodesFile", "codes"),
        ("PatchFile", "checks"),
        ("PatchFile", "galaxy_change"),
        ("PatchFile", "ops"),
        ("PatchFile", "upstream"),
    ]
    for annotation in fields.values():
        null_entry, loc = ([None], 0) if get_origin(annotation) is list else ({"k": None}, "k")
        with pytest.raises(ValidationError) as e:
            TypeAdapter(annotation).validate_python(null_entry)
        assert [(x["loc"], x["type"], x["msg"]) for x in e.value.errors()] == [((loc,), "null_value", NULL_ENTRY)]


def null_key_errors(model: Any, name: str) -> list[tuple[str, str]]:
    """The errors ``model`` reports at its key ``name`` given null: each one's type and message."""
    try:
        model.model_validate({name: None})
    except ValidationError as e:
        return [(x["type"], x["msg"]) for x in e.errors() if x["loc"] == (name,)]
    return []


# Every key of the format models refuses null, unless null is its documented value, so a new one can't read null as
# absent or leave it out like a wrongly typed value.
def test_every_key_of_the_format_models_refuses_null() -> None:
    nullable = []
    required = 0
    for model in format_models():
        for name, field in model.model_fields.items():
            if field.is_required():
                assert name not in model.nullable
                assert null_key_errors(model, name) == [("null_value", NULL_REQUIRED_MESSAGE)], (model.__name__, name)
                required += 1
            elif name in model.nullable:
                nullable.append((model.__name__, name))
                assert null_key_errors(model, name) == []
            else:
                assert null_key_errors(model, name) == [("null_value", NULL_MESSAGE)], (model.__name__, name)
    assert nullable == [("CodeEntry", "url")]
    assert required == 38


# --- engine ---


def test_pre_applies(probe: XmlToolSource) -> None:
    result = run(probe, QUOTE_LABEL)
    assert result.state == APPLIED
    assert result.tree is not None
    assert "echo '$label' >>" in command_text(result.tree.getroot().findtext("command"))
    assert "echo $label >>" in command_text(probe.xml_tree.getroot().findtext("command"))


def test_post_is_already_applied(tmp_path: Path) -> None:
    fixed = write_tool(tmp_path / "fixed.xml", PROBE_TOOL.replace("echo $label", "echo '$label'"))
    assert run(fixed, QUOTE_LABEL).state == ALREADY_APPLIED


@pytest.mark.parametrize(
    "ops",
    [
        pytest.param([text_op("echo $label |", "echo '$label' |")], id="neither"),
        pytest.param([QUOTE_LABEL, text_op("cat '$input1'", "cat -- '$input1'", occurrences=2)], id="wrong_count"),
        # the second op's post-image is already present
        pytest.param([QUOTE_LABEL, text_op("cat -- '$input1'", "cat '$input1'")], id="pre_post_mix"),
    ],
)
def test_neither_or_mix_is_mismatch(probe: XmlToolSource, ops: list[dict[str, Any]]) -> None:
    result = run(probe, *ops)
    assert result.state == MISMATCH
    assert result.tree is None


def test_fixed_content_differing_from_new_is_mismatch(tmp_path: Path) -> None:
    fixed_differently = write_tool(tmp_path / "other.xml", PROBE_TOOL.replace("echo $label", 'echo "$label"'))
    assert run(fixed_differently, QUOTE_LABEL).state == MISMATCH


def test_insertion_with_old_inside_new_is_already_applied_after_apply(probe: XmlToolSource) -> None:
    insert = text_op("cat '$input1'", "#set $x = 1\ncat '$input1'")
    applied = run(probe, insert)
    assert applied.state == APPLIED and applied.tree is not None
    assert evaluate_unit(applied.tree, [PatchOp.model_validate(insert).body]).state == ALREADY_APPLIED


ROUND_TRIP_OPS = {
    "replace_text": QUOTE_LABEL,
    "replace_element": {
        "replace_element": {
            "path": ".//param[@name='label']/sanitizer",
            "old": '<sanitizer><valid initial="string.ascii_letters"/></sanitizer>',
            "new": '<sanitizer invalid_char=""><valid initial="string.ascii_letters"/></sanitizer>',
            "occurrences": 1,
        }
    },
    "add_element": {
        "add_element": {
            "parent": ".//param[@type='integer']",
            "new": '<validator type="in_range" min="0"/>',
            "position": "first",
            "occurrences": 3,
        }
    },
    "remove_element": {
        "remove_element": {
            "path": ".//param[@name='label']/sanitizer/valid",
            "old": '<valid initial="string.ascii_letters"/>',
            "occurrences": 1,
        }
    },
}


@pytest.mark.parametrize("op", ROUND_TRIP_OPS.values(), ids=ROUND_TRIP_OPS.keys())
def test_round_trip(probe: XmlToolSource, op: dict[str, Any]) -> None:
    first = run(probe, op)
    assert first.state == APPLIED, first.detail
    assert first.tree is not None
    body = PatchOp.model_validate(op).body
    assert evaluate_unit(first.tree, [body]).state == ALREADY_APPLIED


def test_add_element_inserts_into_every_parent(probe: XmlToolSource) -> None:
    result = run(probe, ROUND_TRIP_OPS["add_element"])
    assert result.tree is not None
    params = result.tree.getroot().findall(".//param[@type='integer']")
    assert [p[0].tag for p in params] == ["validator"] * 3


@pytest.mark.parametrize("occurrences,state", [(2, MISMATCH), (3, APPLIED), (4, MISMATCH)])
def test_add_element_needs_exact_parent_count(probe: XmlToolSource, occurrences: int, state: str) -> None:
    op = {"add_element": {**ROUND_TRIP_OPS["add_element"]["add_element"], "occurrences": occurrences}}
    assert run(probe, op).state == state


@pytest.mark.parametrize("existing,state", [(False, APPLIED), (True, MISMATCH)])
def test_add_element_refuses_second_singleton(tmp_path: Path, existing: bool, state: str) -> None:
    content = PROBE_TOOL
    if existing:
        content = content.replace(
            "<inputs>", '<configfiles><configfile name="a">x</configfile></configfiles>\n    <inputs>'
        )
    tool_source = write_tool(tmp_path / "configfiles.xml", content)
    op = {
        "add_element": {
            "parent": ".",
            "new": '<configfiles><configfile name="name_file">$label</configfile></configfiles>',
            "position": "before:inputs",
            "occurrences": 1,
        }
    }
    assert run(tool_source, op).state == state


def test_atomic_failure_leaves_source_unchanged(probe: XmlToolSource) -> None:
    before = probe.to_string()
    # both anchors are present, but the first op consumes the second's anchor
    result = run(probe, QUOTE_LABEL, text_op("$label >>", "${label} >>"))
    assert result.state == MISMATCH
    assert result.tree is None
    assert "no longer" in (result.detail or "")
    assert probe.to_string() == before


def test_selector_invariance_failure_is_mismatch(probe: XmlToolSource) -> None:
    ops = [
        {
            "add_element": {
                "parent": ".//param[@name='label']/sanitizer",
                "new": '<mapping initial="none"/>',
                "occurrences": 1,
            }
        },
        {
            "replace_element": {
                "path": ".//param[@name='label']/sanitizer/*",
                "old": '<valid initial="string.ascii_letters"/>',
                "new": '<valid initial="string.digits"/>',
                "occurrences": 1,
            }
        },
    ]
    result = run(probe, *ops)
    assert result.state == MISMATCH
    assert "selector" in (result.detail or "")


def test_parameter_model_change_is_mismatch(probe: XmlToolSource) -> None:
    op = {
        "replace_element": {
            "path": ".//param[@name='a']",
            "old": '<param name="a" type="integer" value="1"/>',
            "new": '<param name="a" type="text" value="1"/>',
            "occurrences": 1,
        }
    }
    result = run(probe, op)
    assert result.state == MISMATCH
    assert result.detail == "parameter model changed"


MODE_PARAM = (
    '<param name="mode" type="select" label="Mode" help="Pick one.">'
    '<option value="fast">Fast</option><option value="slow">Slow</option></param>'
)
COUNT_PARAM = '<param name="count" type="integer" value="1" min="0" label="Count"/>'
QUERY_PARAM = '<param name="query" type="text" value="x"><help>Old query help.</help></param>'
OPTS_SECTION = '<section name="opts" title="Options" help="More options."><param name="flag" type="boolean" label="Flag"/></section>'
VERBOSE_PARAM = '<param name="verbose" type="boolean" truevalue="--tag $count" falsevalue="--quiet"/>'
READS_PARAM = '<param name="reads" type="data" format="txt"/>'
PAIRS_PARAM = '<param name="pairs" type="data_collection" collection_type="paired" format="txt"/>'
TRIM_CONDITIONAL = (
    '<conditional name="trim"><param name="on" type="boolean" truevalue="--trim" falsevalue="--keep"/>'
    '<when value="--trim"><param name="length" type="integer" value="5"/></when><when value="--keep"/></conditional>'
)
MODEL_TOOL = f"""<tool id="model_probe" name="Model Probe" version="1.0" profile="23.0">
    <command>echo '$mode' '$count' '$query' '$opts.flag' > '$output1'</command>
    <inputs>
        {MODE_PARAM}
        {COUNT_PARAM}
        {QUERY_PARAM}
        {OPTS_SECTION}
        {VERBOSE_PARAM}
        {READS_PARAM}
        {PAIRS_PARAM}
        {TRIM_CONDITIONAL}
    </inputs>
    <outputs>
        <data name="output1" format="txt"/>
    </outputs>
</tool>
"""
MODEL_ELEMENTS = {
    "mode": ("inputs/param[@name='mode']", MODE_PARAM),
    "count": ("inputs/param[@name='count']", COUNT_PARAM),
    "query": ("inputs/param[@name='query']", QUERY_PARAM),
    "opts": ("inputs/section[@name='opts']", OPTS_SECTION),
    "verbose": ("inputs/param[@name='verbose']", VERBOSE_PARAM),
    "reads": ("inputs/param[@name='reads']", READS_PARAM),
    "pairs": ("inputs/param[@name='pairs']", PAIRS_PARAM),
    "trim": ("inputs/conditional[@name='trim']", TRIM_CONDITIONAL),
}


@pytest.mark.parametrize(
    "element,old,new,same",
    [
        # what the tool form shows: help and labels of parameters, sections and options
        pytest.param("mode", 'help="Pick one."', 'help="Pick one mode."', True, id="help_attribute"),
        pytest.param("mode", 'label="Mode"', 'label="Speed"', True, id="label"),
        pytest.param("query", "Old query help.", "New query help.", True, id="help_element"),
        pytest.param("count", 'label="Count"', 'label="How many" help="At least zero."', True, id="help_added"),
        pytest.param("mode", ">Fast<", ">Quick<", True, id="option_label"),
        pytest.param(
            "opts", 'title="Options" help="More options."', 'title="Advanced" help="Later."', True, id="section"
        ),
        # what a boolean puts on the command line, and the formats of data inputs
        pytest.param("verbose", "--tag $count", "--tag '$count'", True, id="truevalue"),
        pytest.param("verbose", "--quiet", "--silent", True, id="falsevalue"),
        pytest.param("reads", 'format="txt"', 'format="txt,tabular"', True, id="data_format"),
        pytest.param("pairs", 'format="txt"', 'format="txt,tabular"', True, id="collection_format"),
        pytest.param("trim", "--trim", "--trim-reads", True, id="conditional_truevalue_and_when"),
        # validators stay out of the comparison, as before
        pytest.param(
            "query",
            "<help>Old query help.</help>",
            '<help>Letters only.</help><validator type="regex">^[a-z]+$</validator>',
            True,
            id="validator_added_and_help_reworded",
        ),
        # what a parameter accepts still counts
        pytest.param("count", 'type="integer"', 'type="float"', False, id="type"),
        pytest.param(
            "count", 'type="integer" value="1"', 'type="float" value="1" help="Any number."', False, id="type_and_help"
        ),
        pytest.param("count", 'min="0"', 'min="1"', False, id="min"),
        pytest.param("count", 'value="1"', 'value="2"', False, id="default_value"),
        pytest.param("count", 'min="0"', 'min="0" optional="true"', False, id="optional"),
        pytest.param("mode", 'value="fast"', 'value="quick"', False, id="option_value"),
        pytest.param("mode", "</param>", '<option value="medium">Medium</option></param>', False, id="option_added"),
        pytest.param("mode", 'type="select"', 'type="select" multiple="true"', False, id="multiple"),
        pytest.param("opts", 'name="flag"', 'name="switch"', False, id="renamed"),
        pytest.param("reads", 'format="txt"', 'format="txt" multiple="true"', False, id="data_multiple"),
        # the when no longer matches the test parameter's truevalue, so its inputs are unreachable
        pytest.param("trim", 'truevalue="--trim"', 'truevalue="--trim-reads"', False, id="conditional_truevalue_only"),
    ],
)
def test_parameter_model_comparison(element: str, old: str, new: str, same: bool, tmp_path: Path) -> None:
    tool = write_tool(tmp_path / "model.xml", MODEL_TOOL)
    path, fragment = MODEL_ELEMENTS[element]
    assert old in fragment
    op = {"replace_element": {"path": path, "old": fragment, "new": fragment.replace(old, new), "occurrences": 1}}
    result = run(tool, op)
    if same:
        assert result.state == APPLIED, result.detail
    else:
        assert (result.state, result.detail) == (MISMATCH, "parameter model changed")


def test_ops_outside_inputs_skip_the_parameter_model(probe: XmlToolSource, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []
    build = patch_engine._parameter_model

    def counting(tree: Any) -> Any:
        calls.append(tree)
        return build(tree)

    monkeypatch.setattr(patch_engine, "_parameter_model", counting)
    assert run(probe, QUOTE_LABEL).state == APPLIED
    assert calls == []
    add_validator = {
        "add_element": {
            "parent": ".//param[@name='a']",
            "new": '<validator type="in_range" min="0"/>',
            "occurrences": 1,
        }
    }
    assert run(probe, add_validator).state == APPLIED
    assert len(calls) == 2


# --- checks: evaluation ---

CHECK_TOOL = """<tool id="check_probe" name="Check Probe" version="1.0">
    <command><![CDATA[
echo $label > '$output1'
    ]]></command>
    <inputs>
        <param name="label" type="text" value="x">
            <validator type="regex">^[a-z]+$</validator>
        </param>
        <param name="note" type="text" value="x">
            <validator type="regex">^[a-z ]+$</validator>
        </param>
        <param name="bare" type="text" value="x"/>
        <param name="flipped" type="text" value="x">
            <validator type="regex" negate="true">^[a-z]+$</validator>
        </param>
    </inputs>
    <outputs>
        <data name="output1" format="txt"/>
    </outputs>
</tool>
"""
LABEL_VALIDATOR = ".//param[@name='label']/validator"
LABEL_PATTERN = r"^\^\[a-z\]\+\$$"


def make_check(kind: str, **body: str | None) -> PatchCheck:
    return PatchCheck.model_validate({kind: {"reason": "r", **{k: v for k, v in body.items() if v is not None}}})


def passes(kind: str, tool: str = CHECK_TOOL, **body: str | None) -> bool:
    return check_passes(etree.fromstring(tool), make_check(kind, **body))


@pytest.mark.parametrize(
    "path,pattern,expected",
    [
        pytest.param("command", r"echo \$label", False, id="hit"),
        pytest.param(".//param/validator", r"\[a-z \]", False, id="hit_in_one_of_several"),
        pytest.param("command", r"rm ", True, id="miss"),
        pytest.param(".//param[@name='missing']", r".", True, id="no_element"),
        # without a pattern, any element the path selects fails it
        pytest.param(LABEL_VALIDATOR, None, False, id="no_pattern_element"),
        pytest.param(".//param[@name='bare']/validator", None, True, id="no_pattern_no_element"),
    ],
)
def test_absent_check(path: str, pattern: str | None, expected: bool) -> None:
    assert passes("absent", path=path, pattern=pattern) is expected


SANITIZER_TOOL = """<tool id="sanitizer_probe" name="Sanitizer Probe" version="1.0">
    <command>cat '$input1' > '$output1'</command>
    <inputs>
        <param name="query" type="text" value="x">
            <sanitizer%s/>
        </param>
        <param name="column" type="select">
            <options%s from_file="columns.loc"/>
        </param>
    </inputs>
</tool>
"""


@pytest.mark.parametrize(
    "sanitizer,options,query_passes,options_pass",
    [
        pytest.param("", "", True, True, id="defaults"),
        pytest.param(' sanitize="false"', "", False, True, id="sanitizer_switched_off"),
        pytest.param("", ' sanitize="False"', True, False, id="options_switched_off"),
    ],
)
def test_absent_check_without_a_pattern_selects_by_attribute(
    sanitizer: str, options: str, query_passes: bool, options_pass: bool
) -> None:
    tool = SANITIZER_TOOL % (sanitizer, options)
    assert passes("absent", tool, path="inputs//param[@name='query']/sanitizer[@sanitize]") is query_passes
    assert passes("absent", tool, path=".//options[@sanitize]") is options_pass


@pytest.mark.parametrize(
    "path,pattern,expected",
    [
        pytest.param(LABEL_VALIDATOR, LABEL_PATTERN, True, id="pattern_hit"),
        pytest.param(".//param/validator", r"\[a-z \]", True, id="pattern_hit_in_one_of_several"),
        pytest.param(LABEL_VALIDATOR, r"\[0-9\]", False, id="pattern_miss"),
        pytest.param(".//param[@name='bare']/validator", r".?", False, id="pattern_no_element"),
        pytest.param(LABEL_VALIDATOR, None, True, id="no_pattern_element"),
        pytest.param(".//param[@name='bare']/validator", None, False, id="no_pattern_no_element"),
    ],
)
def test_present_check(path: str, pattern: str | None, expected: bool) -> None:
    assert passes("present", path=path, pattern=pattern) is expected


@pytest.mark.parametrize(
    "within,path,pattern,expected",
    [
        pytest.param(".//param[@name='label']", "validator", LABEL_PATTERN, True, id="all"),
        pytest.param(".//param[@type='text']", "validator", None, False, id="some_by_element"),
        # the only validator under one of them is negated
        pytest.param(".//param[validator]", "validator", None, False, id="some_by_negate"),
        pytest.param(".//param[@name='missing']", "validator", None, True, id="none_selected"),
        # path is relative to each within element
        pytest.param("inputs", "param[@name='label']/validator", LABEL_PATTERN, True, id="relative"),
        pytest.param("inputs", "validator", None, False, id="relative_no_element"),
        pytest.param(LABEL_VALIDATOR, ".", LABEL_PATTERN, True, id="within_element_itself"),
    ],
)
def test_present_check_within(within: str, path: str, pattern: str | None, expected: bool) -> None:
    assert passes("present", within=within, path=path, pattern=pattern) is expected


@pytest.mark.parametrize(
    "pattern,expected",
    [
        pytest.param(None, True, id="all_without_pattern"),
        pytest.param(r"^\^\[a-z", True, id="all_by_pattern"),
        pytest.param(r"\[a-z\]", False, id="some_by_pattern"),
    ],
)
def test_present_check_within_needs_a_match_under_every_element(pattern: str | None, expected: bool) -> None:
    tool = CHECK_TOOL.replace(' negate="true"', "")
    assert passes("present", tool, within=".//param[validator]", path="validator", pattern=pattern) is expected


def test_root_paths_select_the_tool_root() -> None:
    assert passes("present", path=".")
    assert not passes("absent", path=".")
    # the root's own text is the white space before its first child: the model refuses a pattern there, and ''
    for root in (".", ""):
        assert check_passes(etree.fromstring(CHECK_TOOL), unvalidated_check("present", path=root))
        assert check_passes(etree.fromstring(CHECK_TOOL), unvalidated_check("present", path=root, pattern=r"^\s+$"))
        assert check_passes(etree.fromstring(CHECK_TOOL), unvalidated_check("absent", path=root, pattern=r"\S"))


def test_an_element_without_text_reads_as_empty() -> None:
    bare = ".//param[@name='bare']"
    element = etree.fromstring(CHECK_TOOL).find(bare)
    assert element is not None and element.text is None
    assert passes("present", path=bare, pattern="^$")
    assert not passes("absent", path=bare, pattern="^$")


@pytest.mark.parametrize(
    "negate,negated",
    [
        pytest.param(None, False, id="absent"),
        *[pytest.param(v, True, id=v) for v in ("true", "True", " yes ", "1", " on ", "Y", "t")],
        *[pytest.param(v, False, id=v) for v in ("false", "False", "no", "0", "")],
        # any other value isn't negated
        pytest.param("maybe", False, id="other"),
    ],
)
def test_negate_rule(negate: str | None, negated: bool) -> None:
    attrs = {} if negate is None else {"negate": negate}
    assert is_negated(etree.Element("validator", attrs)) is negated


@pytest.mark.parametrize(
    "negate,counted",
    [
        *[pytest.param(v, False, id=v) for v in ("true", "True", " yes ", "1")],
        *[pytest.param(v, True, id=v) for v in ("false", "no", "maybe")],
        pytest.param(None, True, id="missing"),
    ],
)
def test_present_checks_dont_count_negated_elements(negate: str | None, counted: bool) -> None:
    flipped = ".//param[@name='flipped']/validator"
    tool = CHECK_TOOL.replace(' negate="true"', "" if negate is None else f' negate="{negate}"')
    assert passes("present", tool, path=flipped, pattern=r"\[a-z\]") is counted
    assert passes("present", tool, path=flipped) is counted
    assert passes("present", tool, within=".//param[@name='flipped']", path="validator") is counted


def test_absent_checks_and_within_elements_ignore_negate() -> None:
    assert not passes("absent", path=".//param[@name='flipped']/validator", pattern=r"\[a-z\]")
    assert not passes("absent", path=".//param[@name='flipped']/validator")
    negated_param = CHECK_TOOL.replace('<param name="label" type="text" value="x">', '<param name="label" negate="1">')
    assert passes("present", negated_param, within=".//param[@name='label']", path="validator", pattern=LABEL_PATTERN)


def test_failed_checks_lists_the_failing_reasons_in_file_order() -> None:
    checks = [
        PatchCheck.model_validate({"absent": {"path": "command", "pattern": r"\$label", "reason": "first"}}),
        PatchCheck.model_validate({"present": {"path": LABEL_VALIDATOR, "reason": "second"}}),
        PatchCheck.model_validate({"present": {"path": "help", "reason": "third"}}),
        PatchCheck.model_validate({"absent": {"path": "command", "pattern": "rm", "reason": "fourth"}}),
    ]
    root = etree.fromstring(CHECK_TOOL)
    assert failed_checks(root, checks) == ["first", "third"]
    assert failed_checks(root, checks[1:]) == ["third"]
    assert failed_checks(root, [checks[1], checks[3]]) == []


def unvalidated_check(kind: str, **body: str) -> PatchCheck:
    """A check with selectors the model refuses, built without validation (``model_copy`` doesn't validate) from a
    valid one, so its pattern is compiled as validation compiles it.

    The model refuses the selectors known to make lxml raise when it evaluates them, so the handling of one that
    still does is tried on such a check: white space between steps, which lxml reads as a step with an empty tag name
    and refuses once it compares it with an element.
    """
    valid = make_check(kind, **{k: "inputs" if k in ("path", "within") else v for k, v in body.items()})
    return valid.model_copy(update={kind: valid.body.model_copy(update=body)})


@pytest.mark.parametrize("kind,body", [("absent", {"pattern": "x"}), ("present", {})], ids=["absent", "present"])
def test_a_check_lxml_refuses_on_the_tool_fails_without_stopping_it(kind: str, body: dict[str, str]) -> None:
    with pytest.raises(ValidationError, match="whitespace outside a quoted value"):
        make_check(kind, path="inputs/param x", **body)
    check = unvalidated_check(kind, path="inputs/param x", **body)
    root = etree.fromstring(CHECK_TOOL)
    with pytest.raises(ValueError):
        check_passes(root, check)
    assert failed_checks(root, [check, make_check("absent", path="command", pattern="rm")]) == ["r"]


def test_a_check_lxml_refuses_on_a_tool_warns_once_per_selector(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    # the warning is once per selector and error in the process: start from none warned
    monkeypatch.setattr(patch_checks, "_unevaluable", set())
    checks = [
        unvalidated_check("absent", path="inputs/param x", pattern="x"),
        unvalidated_check("present", path="param x", within="inputs"),
    ]
    with caplog.at_level(logging.WARNING, logger="galaxy.tool_util.patches"):
        for _ in range(2):  # another tool, or the same one reloaded
            assert failed_checks(etree.fromstring(CHECK_TOOL), checks) == ["r", "r"]
    warnings = [r.getMessage() for r in caplog.records if "can't be evaluated" in r.getMessage()]
    prefix = "tool patches: a check with path"
    assert [message.rsplit(": ", 1)[0] for message in warnings] == [
        f"{prefix} 'inputs/param x' can't be evaluated on a tool, counted as failing: ValueError",
        f"{prefix} 'param x' within 'inputs' can't be evaluated on a tool, counted as failing: ValueError",
    ]


MIXED_WITHOUT_SECURITY_OPS = compat_doc(
    {**QUOTE_LABEL, "kind": "compat"}, {**NE_OP, "kind": "python2to3"}, kind="mixed"
)


@pytest.mark.parametrize(
    "doc,read",
    [
        pytest.param({**security_doc({**QUOTE_LABEL, "note": "x"}), "checks": CHECKS}, True, id="security_with_ops"),
        pytest.param(
            {**MIXED_SECURITY_AND_COMPAT, "reproducibility": "unknown", "checks": CHECKS}, True, id="mixed_security_op"
        ),
        pytest.param({**security_doc(QUOTE_LABEL), "ops": [], "checks": CHECKS}, False, id="security_without_ops"),
        pytest.param({**security_doc(QUOTE_LABEL), "ops": "x", "checks": CHECKS}, False, id="ops_not_a_list"),
        pytest.param({**compat_doc(QUOTE_LABEL), "checks": CHECKS}, False, id="compat"),
        pytest.param({**MIXED_WITHOUT_SECURITY_OPS, "checks": CHECKS}, False, id="mixed_without_security_op"),
        pytest.param({**security_doc(QUOTE_LABEL), "checks": [*CHECKS, {"absent": {}}]}, False, id="invalid_check"),
        pytest.param({**security_doc(QUOTE_LABEL), "checks": [*CHECKS, None]}, False, id="null_check"),
        pytest.param({**security_doc(QUOTE_LABEL), "checks": []}, False, id="empty_checks"),
        pytest.param(security_doc(QUOTE_LABEL), False, id="no_checks"),
        pytest.param(["not", "a", "mapping"], False, id="not_a_mapping"),
    ],
)
def test_standalone_checks_of_a_file_that_fails_to_load(doc: Any, read: bool) -> None:
    checks = standalone_checks(doc)
    if read:
        assert checks is not None
        assert [c.body.reason for c in checks] == [ABSENT_BODY["reason"], PRESENT_BODY["reason"]]
    else:
        assert checks is None


def test_checks_reuse_the_patterns_compiled_with_the_file(monkeypatch: pytest.MonkeyPatch) -> None:
    patch = PatchFile.model_validate(security_doc(QUOTE_LABEL, checks=CHECKS))
    assert patch.checks is not None
    root = etree.fromstring(PROBE_TOOL)

    def no_compile(*args: Any, **kwds: Any) -> Any:
        raise AssertionError("pattern compiled again")

    monkeypatch.setattr(re, "compile", no_compile)
    for _ in range(2):
        assert failed_checks(root, patch.checks) == [ABSENT_BODY["reason"], PRESENT_BODY["reason"]]


# the format's example check, for Galaxy's test tool
IDENTIFIER_CHECK = {
    "absent": {
        "path": "command",
        "pattern": r"\$\{?input1\.element_identifier\}?(?!\.replace\()",
        "reason": "The input's element identifier reaches the shell unsanitized.",
    }
}


@pytest.mark.parametrize(
    "tool,failed",
    [
        pytest.param("identifier_single_unsanitized.xml", [IDENTIFIER_CHECK["absent"]["reason"]], id="unfixed"),
        pytest.param("identifier_single_unsanitized_fixed.xml", [], id="fixed"),
    ],
)
def test_identifier_check_on_the_test_tool(tool: str, failed: list[str]) -> None:
    tool_source = get_tool_source(functional_test_tool_path(tool))
    assert isinstance(tool_source, XmlToolSource)
    check = PatchCheck.model_validate(IDENTIFIER_CHECK)
    assert failed_checks(tool_source.xml_tree.getroot(), [check]) == failed


# --- keys ---


@pytest.mark.parametrize("segment", ["1.4.5+Galaxy2", "probe_mixedCase", "PROBE: tool42", "a!b%c", "é", "x.y"])
def test_segments_are_stored_verbatim(segment: str) -> None:
    assert is_valid_segment(segment)


@pytest.mark.parametrize("segment", ["", ".", "..", ".hidden"])
def test_invalid_segments(segment: str) -> None:
    assert not is_valid_segment(segment)


def test_patch_key_from_shed_guid_drops_host(probe: XmlToolSource) -> None:
    guid = "toolshed.example.org/repos/Owner1/repo_a/patch_probe/1.0+galaxy7"
    assert patch_key(probe, guid) == ("Owner1", "repo_a", "patch_probe", "1.0+galaxy7")


@pytest.mark.parametrize("guid", [None, "patch_probe"])
def test_patch_key_for_non_shed_tools(probe: XmlToolSource, guid: str | None) -> None:
    assert patch_key(probe, guid) == ("_local", "patch_probe", "1.0+galaxy0")


def test_malformed_shed_guid_has_no_key(probe: XmlToolSource) -> None:
    assert patch_key(probe, "toolshed.example.org/repos/owner/repo/patch_probe") is None


# --- dirstate ---

NODE = bytes(range(20))


def _hg_dir(tmp_path: Path, dirstate: bytes, requires: str = "revlogv1\nstore\n") -> Path:
    repo = tmp_path / "repo"
    (repo / ".hg").mkdir(parents=True)
    (repo / ".hg" / "requires").write_text(requires)
    (repo / ".hg" / "dirstate").write_bytes(dirstate)
    return repo


def test_dirstate_v1(tmp_path: Path) -> None:
    repo = _hg_dir(tmp_path, NODE + b"\0" * 20 + b"n" + b"\0" * 16)
    assert read_working_parent(str(repo)) == NODE.hex()


def test_dirstate_v2_docket(tmp_path: Path) -> None:
    docket = struct.pack(">12s32s32s44sLB", b"dirstate-v2\n", NODE, b"", b"\0" * 44, 0, 4) + b"abcd"
    repo = _hg_dir(tmp_path, docket, requires="dirstate-v2\nrevlogv1\nstore\n")
    assert read_working_parent(str(repo)) == NODE.hex()


@pytest.mark.parametrize(
    "dirstate,requires",
    [
        pytest.param(b"", "store\n", id="empty"),
        pytest.param(b"\0" * 40, "store\n", id="null_parent"),
        pytest.param(b"short", "store\n", id="truncated"),
        pytest.param(NODE + b"\0" * 20, "dirstate-v2\n", id="v2_required_without_marker"),
    ],
)
def test_unreadable_dirstate(tmp_path: Path, dirstate: bytes, requires: str) -> None:
    assert read_working_parent(str(_hg_dir(tmp_path, dirstate, requires))) is None


def test_missing_dirstate(tmp_path: Path) -> None:
    assert read_working_parent(str(tmp_path)) is None


# --- collections and database ---

LOCAL_PROBE = "_local/patch_probe/1.0+galaxy0.yml"
LOCAL_KEY = ("_local", "patch_probe", "1.0+galaxy0")
SHED_GUID = "toolshed.example.org/repos/owner1/repo_a/patch_probe/1.0+galaxy0"
SHED_PROBE = "owner1/repo_a/patch_probe/1.0+galaxy0"
SHED_KEY = ("owner1", "repo_a", "patch_probe", "1.0+galaxy0")
NODE_HEX = NODE.hex()
OVERRIDE_REL = f"{SHED_PROBE}/@{NODE_HEX[:12]}.yml"
OVERRIDE_OP = text_op("cat '$input1' >", "cat -- '$input1' >")
DIRSTATE_V1 = NODE + b"\0" * 20
DIRSTATE_V2 = struct.pack(">12s32s32s44sLB", b"dirstate-v2\n", NODE, b"", b"\0" * 44, 0, 4) + b"abcd"
ADVISORY_ONLY = {"ops": None, "reproducibility": None, "reproducibility_doc": None}
CODES = {"partial_fix": {"level": "must_fix", "actions": ["upgrade"], "message": "Upgrade to {fixed_in} or later."}}
REQUIREMENT_TOOL = PROBE_TOOL.replace(
    "<inputs>",
    '<requirements><requirement type="package" version="1.0">probe</requirement></requirements>\n    <inputs>',
)
REQUIREMENT_OP = {
    "replace_element": {
        "path": "requirements/requirement",
        "old": '<requirement type="package" version="1.0">probe</requirement>',
        "new": '<requirement type="package" version="1.1">probe</requirement>',
        "occurrences": 1,
    }
}


def load_db(*roots: Path, **kwds: Any) -> ToolPatchDatabase:
    return load_tool_patch_database([str(r) for r in roots], **kwds)


def refusal(db: ToolPatchDatabase, tool_source: ToolSource, guid: str | None = None) -> str:
    """Why ``db`` keeps ``tool_source`` from loading."""
    with pytest.raises(UnreadableToolPatchError) as e:
        db.apply_patches(tool_source, guid=guid)
    return str(e.value)


def refusal_line(rel: str = LOCAL_PROBE, name: str = "test-patches", key: str = LOCAL_PROBE[: -len(".yml")]) -> str:
    return (
        f"tool patches: {key} is not loaded: Galaxy can't read patches/{rel} in {name} 2026.11.25,"
        " which may hold a security patch for it. Update the collection, or upgrade Galaxy if the collection is for a"
        " later release, then restart Galaxy."
    )


def patch_states(tool_source: ToolSource) -> list[PatchState]:
    assert tool_source.patch_state is not None
    return tool_source.patch_state.states


def states_of(tool_source: ToolSource) -> list[str]:
    return [s.state for s in patch_states(tool_source)]


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def shed_repo_tool(tmp_path: Path, dirstate: bytes = DIRSTATE_V1, requires: str = "store\n") -> XmlToolSource:
    return write_tool(_hg_dir(tmp_path, dirstate, requires) / "tools" / "probe.xml")


def test_miss_returns_same_object(tmp_path: Path, probe: XmlToolSource) -> None:
    db = load_db(write_collection(tmp_path / "c", {"_local/other_tool/1.0.yml": security_doc(QUOTE_LABEL)}))
    assert db.apply_patches(probe) is probe
    assert probe.patch_state is None
    assert db.digest_for(LOCAL_KEY) is None


@pytest.mark.parametrize(
    "rel,guid",
    [(LOCAL_PROBE, SHED_GUID), (f"{SHED_PROBE}.yml", None), (f"{SHED_PROBE}.yml", "patch_probe")],
    ids=["shed_guid_vs_local_key", "no_guid_vs_shed_key", "bare_id_vs_shed_key"],
)
def test_shed_and_local_keys_never_cross(tmp_path: Path, probe: XmlToolSource, rel: str, guid: str | None) -> None:
    db = load_db(write_collection(tmp_path / "c", {rel: security_doc(QUOTE_LABEL)}))
    assert db.apply_patches(probe, guid=guid) is probe
    assert probe.patch_state is None


@pytest.mark.parametrize(
    "rel,guid,key", [(LOCAL_PROBE, None, LOCAL_KEY), (f"{SHED_PROBE}.yml", SHED_GUID, SHED_KEY)], ids=["local", "shed"]
)
def test_applied_patch_rebuilds_tool_source(
    tmp_path: Path, probe: XmlToolSource, rel: str, guid: str | None, key: tuple[str, ...]
) -> None:
    root = write_collection(tmp_path / "c", {rel: security_doc(QUOTE_LABEL)})
    db = load_db(root)
    before = probe.to_string()

    patched = db.apply_patches(probe, guid=guid)

    assert patched is not probe
    assert "echo '$label' >>" in command_text(patched.parse_command())
    assert "echo '$label'" in patched.to_string()
    assert probe.to_string() == before
    assert probe.patch_state is None
    assert (patched.source_path, patched.macro_paths) == (probe.source_path, probe.macro_paths)
    info = patched.patch_state
    assert info is not None and info.digest == db.digest_for(key)
    (state,) = info.states
    assert (state.state, state.kind, state.key, state.path) == ("applied", "security", "/".join(key), f"patches/{rel}")
    assert state.digest == hashlib.sha256((root / "patches" / rel).read_bytes()).hexdigest()
    assert (state.collection.name, state.collection.version) == ("test-patches", "2026.11.25")
    assert (state.reproducibility, state.reproducibility_doc, state.upstream[0].pr) == ("unusual_inputs", DOC, 1)
    assert state.advisory is None


def test_security_ops_without_upstream_apply(tmp_path: Path, probe: XmlToolSource) -> None:
    db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: security_doc(QUOTE_LABEL, upstream=[])}))
    patched = db.apply_patches(probe)
    assert "echo '$label' >>" in command_text(patched.parse_command())
    (state,) = patch_states(patched)
    assert (state.state, state.kind, state.upstream) == ("applied", "security", [])


REVIEW_FINDING_CODES = {
    "review_finding": {"level": "consider", "actions": ["info"], "message": "No upstream release fixes this advisory."}
}


def test_review_finding_advisory_shows_like_any_security_advisory(tmp_path: Path, probe: XmlToolSource) -> None:
    db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: REVIEW_FINDING}, codes=REVIEW_FINDING_CODES))
    assert db.apply_patches(probe) is probe
    (state,) = patch_states(probe)
    assert (state.state, state.kind, state.upstream) == ("advisory", "security", [])
    assert state.advisory is not None
    assert (state.advisory.code, state.advisory.level, state.advisory.vulnerable, state.advisory.fixed_in) == (
        "review_finding",
        "consider",
        True,
        "none",
    )


def test_ops_with_review_finding_advisory_apply(tmp_path: Path, probe: XmlToolSource) -> None:
    db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: OPS_AND_REVIEW_FINDING}, codes=REVIEW_FINDING_CODES))
    patched = db.apply_patches(probe)
    assert "echo '$label' >>" in command_text(patched.parse_command())
    (state,) = patch_states(patched)
    assert (state.state, state.kind, state.upstream) == ("applied", "security", [])
    assert state.advisory is not None and state.advisory.code == "review_finding"


MIXED_CASE_TOOL = PROBE_TOOL.replace('id="patch_probe"', 'id="Patch_Probe"')


@pytest.mark.parametrize(
    "rel,states",
    [
        ("_local/Patch_Probe/1.0+galaxy0.yml", ["applied"]),
        ("_local/patch_probe/1.0+galaxy0.yml", None),
        ("_local/!patch_!probe/1.0+galaxy0.yml", None),
    ],
    ids=["verbatim", "other_case", "go_encoded"],
)
def test_mixed_case_key_matches_verbatim_and_exactly(tmp_path: Path, rel: str, states: list[str] | None) -> None:
    tool = write_tool(tmp_path / "t.xml", MIXED_CASE_TOOL)
    patched = load_db(write_collection(tmp_path / "c", {rel: security_doc(QUOTE_LABEL)})).apply_patches(tool)
    assert (states_of(patched) if states else patched.patch_state) == states


def test_mixed_case_shed_key_matches_verbatim(tmp_path: Path) -> None:
    tool = write_tool(tmp_path / "t.xml", MIXED_CASE_TOOL)
    key = "Owner1/repo_A/Patch_Probe/1.0+galaxy0"
    guid = f"toolshed.example.org/repos/{key}"
    root = write_collection(tmp_path / "c", {f"{key}.yml": security_doc(QUOTE_LABEL)})
    (state,) = patch_states(load_db(root).apply_patches(tool, guid=guid))
    assert (state.state, state.key) == ("applied", key)


def test_patching_twice_equals_once(tmp_path: Path, probe: XmlToolSource) -> None:
    db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}))
    once = db.apply_patches(probe)
    text = once.to_string()
    assert db.apply_patches(once) is once
    assert states_of(once) == ["already_applied"]
    assert once.to_string() == text


OTHER_PROBE = "_local/other_probe/1.0+galaxy0.yml"


def refs(*names: str) -> list[tuple[str, str]]:
    return [(name, "2026.11.25") for name in names]


def shadowed_of(state: PatchState) -> list[tuple[str, str]]:
    return [(ref.name, ref.version) for ref in state.shadowed]


def test_first_collection_with_a_file_supplies_the_patch(tmp_path: Path, probe: XmlToolSource) -> None:
    first = write_collection(tmp_path / "first", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}, name="first")
    unrelated = write_collection(tmp_path / "unrelated", {OTHER_PROBE: security_doc(QUOTE_LABEL)}, name="unrelated")
    second = write_collection(
        tmp_path / "second", {LOCAL_PROBE: security_doc(text_op("echo '$label'", "echo -- '$label'"))}, name="second"
    )

    patched = load_db(first, unrelated, second).apply_patches(probe)
    command = command_text(patched.parse_command())
    assert "echo '$label' >>" in command and "echo --" not in command
    (state,) = patch_states(patched)
    assert (state.collection.name, state.state) == ("first", "applied")
    assert shadowed_of(state) == refs("second")
    (as_dict,) = patches_as_dicts(patched.patch_state) or []
    assert as_dict["shadowed"] == [{"name": "second", "version": "2026.11.25"}]


def test_supplier_mismatch_doesnt_fall_through(tmp_path: Path, probe: XmlToolSource) -> None:
    first = write_collection(tmp_path / "first", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}, name="first")
    # its anchor is what the first collection's patch would write, so it mismatches the installed tool
    second = write_collection(
        tmp_path / "second", {LOCAL_PROBE: security_doc(text_op("echo '$label'", "echo -- '$label'"))}, name="second"
    )

    patched = load_db(second, first).apply_patches(probe)

    assert patched is probe
    (state,) = patch_states(patched)
    assert (state.collection.name, state.state) == ("second", "mismatch")
    assert shadowed_of(state) == refs("first")
    assert "echo $label >>" in command_text(patched.parse_command())


def test_every_state_names_the_shadowed_collections(tmp_path: Path, probe: XmlToolSource) -> None:
    doc = security_doc(text_op("absent anchor", "x"), advisory=ADVISORY)
    first = write_collection(tmp_path / "first", {LOCAL_PROBE: doc}, name="first")
    second = write_collection(tmp_path / "second", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}, name="second")
    third = write_collection(tmp_path / "third", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}, name="third")

    states = patch_states(load_db(first, second, third).apply_patches(probe))

    assert [s.state for s in states] == ["mismatch", "advisory"]
    assert all(shadowed_of(s) == refs("second", "third") for s in states)


def test_unshadowed_states_have_no_shadowed_collections(tmp_path: Path, probe: XmlToolSource) -> None:
    root = write_collection(tmp_path / "c", {LOCAL_PROBE: security_doc(QUOTE_LABEL)})
    (state,) = patch_states(load_db(root).apply_patches(probe))
    assert state.shadowed == []


def test_advisory_only_file_masks_later_collections(tmp_path: Path, probe: XmlToolSource) -> None:
    opt_out = security_doc(**ADVISORY_ONLY, advisory={**ADVISORY, "code": "partial_fix"})
    first = write_collection(tmp_path / "first", {LOCAL_PROBE: opt_out}, name="first", codes=CODES)
    second = write_collection(tmp_path / "second", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}, name="second")

    patched = load_db(first, second).apply_patches(probe)

    assert patched is probe
    (state,) = patch_states(patched)
    assert (state.collection.name, state.state) == ("first", "advisory")
    assert shadowed_of(state) == refs("second")
    assert "echo $label >>" in command_text(patched.parse_command())


@pytest.mark.parametrize("order", ["version_first", "override_first"])
def test_collection_order_beats_override_specificity(tmp_path: Path, order: str) -> None:
    tool = shed_repo_tool(tmp_path)
    versions = write_collection(
        tmp_path / "versions", {f"{SHED_PROBE}.yml": security_doc(QUOTE_LABEL)}, name="versions"
    )
    overrides = write_collection(tmp_path / "overrides", {OVERRIDE_REL: security_doc(OVERRIDE_OP)}, name="overrides")
    db = load_db(versions, overrides) if order == "version_first" else load_db(overrides, versions)

    patched = db.apply_patches(tool, guid=SHED_GUID)

    (state,) = patch_states(patched)
    command = command_text(patched.parse_command())
    if order == "version_first":
        assert (state.collection.name, state.path) == ("versions", f"patches/{SHED_PROBE}.yml")
        assert shadowed_of(state) == refs("overrides")
        assert "echo '$label' >>" in command and "cat -- " not in command
    else:
        assert (state.collection.name, state.path) == ("overrides", f"patches/{OVERRIDE_REL}")
        assert shadowed_of(state) == refs("versions")
        assert "cat -- '$input1'" in command and "echo $label >>" in command
    # a shadowed collection's override selects the file whose checks run, so the changeset is read either way
    assert db.changeset_for(SHED_KEY, str(tool.source_path)) == NODE_HEX
    assert patched.patch_state is not None
    assert db.tool_digest(SHED_KEY, str(tool.source_path)) == patched.patch_state.digest


@pytest.mark.parametrize("case", ["other_changeset", "other_content"])
def test_unusable_file_in_the_first_collection_still_shadows(
    tmp_path: Path, case: str, caplog: pytest.LogCaptureFixture
) -> None:
    tool = shed_repo_tool(tmp_path)
    cases: dict[str, dict[str, Any]] = {
        "other_changeset": {f"{SHED_PROBE}/@ffffffffffff.yml": security_doc(OVERRIDE_OP)},
        "other_content": {
            OVERRIDE_REL: security_doc(**ADVISORY_ONLY, advisory={**ADVISORY, "expanded_sha256": "0" * 64})
        },
    }
    first = write_collection(tmp_path / "first", cases[case], name="first")
    second = write_collection(tmp_path / "second", {f"{SHED_PROBE}.yml": security_doc(QUOTE_LABEL)}, name="second")
    db = load_db(first, second)

    with caplog.at_level(logging.INFO, logger="galaxy.tool_util.patches"):
        patched = db.apply_patches(tool, guid=SHED_GUID)

    assert patched is tool and patched.patch_state is not None
    # the second collection's file shows, with the supplier that has no usable file for the tool
    (state,) = patched.patch_state.states
    assert (state.state, state.kind, state.collection.name, state.path, state.shadowed) == (
        "shadowed",
        "security",
        "second",
        f"patches/{SHED_PROBE}.yml",
        [],
    )
    assert state.detail == "first 2026.11.25 supplies this tool's patches and has no usable file for it"
    assert (state.checks, state.failed_checks) == (None, [])
    # the shadowed file's checks could run on the tool, so it has a digest
    assert patched.patch_state.digest is not None
    assert patched.patch_state.digest == db.tool_digest(SHED_KEY, str(tool.source_path))
    unpatched = [r for r in caplog.records if "loads unpatched" in r.getMessage()]
    expected = (
        f"tool patches: {SHED_PROBE} loads unpatched: first 2026.11.25 has no usable file for it"
        " and shadows second 2026.11.25"
    )
    assert [(r.levelname, r.getMessage()) for r in unpatched] == [("WARNING", expected)]


def withheld_line(broken_rel: str, withheld_rel: str) -> str:
    return (
        f"tool patches: {SHED_PROBE} is not loaded: Galaxy can't read patches/{broken_rel} in first 2026.11.25,"
        f" which keeps the security patch patches/{withheld_rel} in second 2026.11.25 off it. Update the collection, or"
        " upgrade Galaxy if the collection is for a later release, then restart Galaxy."
    )


BROKEN_COMPAT = compat_doc({**QUOTE_LABEL, "note": "x"})
VERSION_REL = f"{SHED_PROBE}.yml"


@pytest.mark.parametrize(
    "first_files,broken_rel",
    [
        pytest.param({VERSION_REL: BROKEN_COMPAT}, VERSION_REL, id="compat"),
        pytest.param({VERSION_REL: python2to3_doc({**NE_OP, "note": "x"})}, VERSION_REL, id="python2to3"),
        pytest.param({OVERRIDE_REL: BROKEN_COMPAT}, OVERRIDE_REL, id="override"),
        pytest.param(
            {OVERRIDE_REL: compat_doc(text_op("absent anchor", "x")), VERSION_REL: BROKEN_COMPAT},
            VERSION_REL,
            id="version_file_after_a_mismatching_override",
        ),
    ],
)
@pytest.mark.parametrize("withheld_rel", [VERSION_REL, OVERRIDE_REL])
def test_a_broken_file_that_keeps_a_security_patch_off_the_tool_keeps_it_from_loading(
    tmp_path: Path, first_files: dict[str, Any], broken_rel: str, withheld_rel: str
) -> None:
    tool = shed_repo_tool(tmp_path)
    first = write_collection(tmp_path / "first", first_files, name="first")
    second = write_collection(tmp_path / "second", {withheld_rel: security_doc(QUOTE_LABEL)}, name="second")

    assert refusal(load_db(first, second), tool, SHED_GUID) == withheld_line(broken_rel, withheld_rel)
    # the later collection alone would have patched it
    assert states_of(load_db(second).apply_patches(tool, guid=SHED_GUID)) == ["applied"]


def test_a_broken_file_blocks_for_any_later_collection(tmp_path: Path) -> None:
    tool = shed_repo_tool(tmp_path)
    first = write_collection(tmp_path / "first", {VERSION_REL: BROKEN_COMPAT}, name="first")
    also_broken = write_collection(tmp_path / "also_broken", {VERSION_REL: BROKEN_COMPAT}, name="also_broken")
    second = write_collection(tmp_path / "second", {VERSION_REL: security_doc(QUOTE_LABEL)}, name="second")
    assert refusal(load_db(first, also_broken, second), tool, SHED_GUID) == withheld_line(VERSION_REL, VERSION_REL)

    # so does one behind a readable compat file, which would keep the patch off the tool by itself
    compat = write_collection(tmp_path / "compat", {VERSION_REL: compat_doc(QUOTE_LABEL)}, name="compat")
    assert refusal(load_db(first, compat, second), tool, SHED_GUID) == withheld_line(VERSION_REL, VERSION_REL)
    assert states_of(load_db(compat, second).apply_patches(tool, guid=SHED_GUID)) == ["applied"]

    # one that can't be read may hold a security patch
    broken_security = security_doc({**QUOTE_LABEL, "note": "x"})
    unreadable = write_collection(tmp_path / "unreadable", {VERSION_REL: broken_security}, name="unreadable")
    assert refusal(load_db(first, unreadable), tool, SHED_GUID) == refusal_line(VERSION_REL, "unreadable", SHED_PROBE)


@pytest.mark.parametrize(
    "later,alone",
    [
        pytest.param(compat_doc(QUOTE_LABEL), "applied", id="compat"),
        pytest.param(security_doc(text_op("absent anchor", "x")), "mismatch", id="mismatching"),
        pytest.param(
            security_doc(text_op("echo -- $label >>", "echo $label >>")), "already_applied", id="already_applied"
        ),
        pytest.param(
            security_doc(QUOTE_LABEL, reproducibility="ordinary_inputs"), "advisory", id="held_back_by_the_site"
        ),
    ],
)
def test_a_broken_compat_file_that_keeps_no_security_patch_off_the_tool_lets_it_load(
    tmp_path: Path, later: dict[str, Any], alone: str
) -> None:
    tool = shed_repo_tool(tmp_path)
    first = write_collection(tmp_path / "first", {VERSION_REL: BROKEN_COMPAT}, name="first")
    second = write_collection(tmp_path / "second", {VERSION_REL: later}, name="second")
    kwds = {"reproducibility": "unusual_inputs", "galaxy_series": "26.1"}
    assert load_db(first, second, **kwds).apply_patches(tool, guid=SHED_GUID) is tool
    # what the later collection's file does to the tool by itself
    states = states_of(load_db(second, **kwds).apply_patches(tool, guid=SHED_GUID))
    assert states == [alone]


def test_a_broken_compat_override_gives_way_to_its_collections_version_file(tmp_path: Path) -> None:
    files = {OVERRIDE_REL: BROKEN_COMPAT, VERSION_REL: security_doc(QUOTE_LABEL)}
    first = write_collection(tmp_path / "first", files, name="first")
    second = write_collection(tmp_path / "second", {VERSION_REL: security_doc(OVERRIDE_OP)}, name="second")
    patched = load_db(first, second).apply_patches(shed_repo_tool(tmp_path), guid=SHED_GUID)
    (state,) = patch_states(patched)
    assert (state.state, state.collection.name, state.path) == ("applied", "first", f"patches/{VERSION_REL}")


def test_no_unpatched_line_without_shadowing_or_with_a_state(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    tool = shed_repo_tool(tmp_path)
    other_changeset = {f"{SHED_PROBE}/@ffffffffffff.yml": security_doc(OVERRIDE_OP)}
    alone = write_collection(tmp_path / "alone", other_changeset, name="alone")
    first = write_collection(tmp_path / "first", {f"{SHED_PROBE}.yml": security_doc(QUOTE_LABEL)}, name="first")
    second = write_collection(tmp_path / "second", {f"{SHED_PROBE}.yml": security_doc(QUOTE_LABEL)}, name="second")

    with caplog.at_level(logging.INFO, logger="galaxy.tool_util.patches"):
        assert patch_states(load_db(alone).apply_patches(tool, guid=SHED_GUID)) == []
        assert len(patch_states(load_db(first, second).apply_patches(tool, guid=SHED_GUID))) == 1

    assert not [r for r in caplog.records if "loads unpatched" in r.getMessage()]


def test_collections_sharing_a_name_warn_once(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    first = write_collection(tmp_path / "first", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}, name="same")
    other = write_collection(tmp_path / "other", {}, name="other")
    second = write_collection(tmp_path / "second", {OTHER_PROBE: security_doc(QUOTE_LABEL)}, name="same")

    with caplog.at_level(logging.WARNING, logger="galaxy.tool_util.patches"):
        load_db(first, other, second)

    (record,) = [r for r in caplog.records if "share the name" in r.getMessage()]
    assert record.levelname == "WARNING"
    assert record.getMessage() == (
        f"tool patches: collections {first.resolve()}, {second.resolve()} share the name same;"
        " patch states don't tell them apart"
    )


def test_collections_with_distinct_names_dont_warn(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    first = write_collection(tmp_path / "first", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}, name="first")
    second = write_collection(tmp_path / "second", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}, name="second")
    with caplog.at_level(logging.WARNING, logger="galaxy.tool_util.patches"):
        load_db(first, second)
    assert not [r for r in caplog.records if "share the name" in r.getMessage()]


def test_reordering_collections_that_hold_a_key_changes_its_digest(tmp_path: Path) -> None:
    first = write_collection(tmp_path / "first", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}, name="first")
    second = write_collection(tmp_path / "second", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}, name="second")
    forward, backward = load_db(first, second), load_db(second, first)
    assert forward.digest_for(LOCAL_KEY) != backward.digest_for(LOCAL_KEY)
    assert forward.token() != backward.token()


def test_digest_follows_the_shadowed_collections_and_their_files(tmp_path: Path) -> None:
    first = write_collection(tmp_path / "first", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}, name="first")
    second = write_collection(tmp_path / "second", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}, name="second")
    shadowing = load_db(first, second).digest_for(LOCAL_KEY)
    assert shadowing != load_db(first).digest_for(LOCAL_KEY)
    assert load_db(first, second).digest_for(LOCAL_KEY) == shadowing

    # a shadowed file's checks run on the tool, so its content counts
    write_collection(second, {LOCAL_PROBE: security_doc(QUOTE_LABEL, reproducibility_doc="Other doc.")}, name="second")
    changed = load_db(first, second).digest_for(LOCAL_KEY)
    assert changed != shadowing
    write_collection(second, {}, name="second", extra={"version": "2026.12.01"})
    assert load_db(first, second).digest_for(LOCAL_KEY) not in (shadowing, changed)


def test_each_shadowed_key_logs_once_at_startup_at_debug(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    first = write_collection(
        tmp_path / "first",
        {LOCAL_PROBE: security_doc(QUOTE_LABEL), OTHER_PROBE: security_doc(QUOTE_LABEL)},
        name="first",
    )
    second = write_collection(
        tmp_path / "second",
        {LOCAL_PROBE: security_doc(QUOTE_LABEL), OVERRIDE_REL: security_doc(OVERRIDE_OP)},
        name="second",
    )
    third = write_collection(
        tmp_path / "third",
        {LOCAL_PROBE: security_doc(QUOTE_LABEL), f"{SHED_PROBE}.yml": security_doc(QUOTE_LABEL)},
        name="third",
    )
    with caplog.at_level(logging.DEBUG, logger="galaxy.tool_util.patches"):
        load_db(first, second, third)
    shadowing = [r for r in caplog.records if "shadows" in r.getMessage()]
    assert {r.levelname for r in shadowing} == {"DEBUG"}
    assert sorted(r.getMessage() for r in shadowing) == [
        "tool patches: _local/patch_probe/1.0+galaxy0 from first 2026.11.25; shadows second 2026.11.25, third 2026.11.25",
        "tool patches: owner1/repo_a/patch_probe/1.0+galaxy0 from second 2026.11.25; shadows third 2026.11.25",
    ]


def test_key_held_by_one_of_several_collections_applies_from_it(tmp_path: Path, probe: XmlToolSource) -> None:
    first = write_collection(tmp_path / "first", {OTHER_PROBE: security_doc(QUOTE_LABEL)}, name="first")
    second = write_collection(tmp_path / "second", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}, name="second")
    for order in ((first, second), (second, first)):
        patched = load_db(*order).apply_patches(probe)
        assert "echo '$label' >>" in command_text(patched.parse_command())
        assert [(s.collection.name, s.state, s.path) for s in patch_states(patched)] == [
            ("second", "applied", f"patches/{LOCAL_PROBE}")
        ]


def test_collections_with_disjoint_keys_each_apply(tmp_path: Path) -> None:
    probe = write_tool(tmp_path / "tools" / "probe.xml")
    other = write_tool(tmp_path / "tools" / "other.xml", PROBE_TOOL.replace('id="patch_probe"', 'id="other_probe"'))
    first = write_collection(tmp_path / "first", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}, name="first")
    second = write_collection(tmp_path / "second", {OTHER_PROBE: security_doc(QUOTE_LABEL)}, name="second")
    db = load_db(first, second)
    for tool, name in ((probe, "first"), (other, "second")):
        (state,) = patch_states(db.apply_patches(tool))
        assert (state.collection.name, state.state) == (name, "applied")


def test_digest_of_a_key_held_by_one_collection_ignores_the_others_order(tmp_path: Path) -> None:
    first = write_collection(tmp_path / "first", {OTHER_PROBE: security_doc(QUOTE_LABEL)}, name="first")
    second = write_collection(tmp_path / "second", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}, name="second")
    assert load_db(first, second).digest_for(LOCAL_KEY) == load_db(second, first).digest_for(LOCAL_KEY)
    assert load_db(first, second).token() != load_db(second, first).token()


@pytest.mark.parametrize(
    "series,state", [("26.0", "skipped"), ("26.1", "applied"), ("27.0", "applied"), (None, "applied")]
)
def test_needed_from_gate(tmp_path: Path, probe: XmlToolSource, series: str | None, state: str) -> None:
    db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: compat_doc(QUOTE_LABEL)}), galaxy_series=series)
    patched = db.apply_patches(probe)
    assert states_of(patched) == [state]
    assert (patched is probe) == (state == "skipped")


@pytest.mark.parametrize("series", ["26", "26.1.0", "dev"])
def test_invalid_galaxy_series(tmp_path: Path, series: str) -> None:
    with pytest.raises(ValueError):
        load_db(write_collection(tmp_path / "c", {}), galaxy_series=series)


def test_mixed_file_evaluates_kinds_separately(tmp_path: Path, probe: XmlToolSource) -> None:
    doc = security_doc(
        {**QUOTE_LABEL, "kind": "security"},
        {**text_op("absent anchor", "x"), "kind": "compat"},
        kind="mixed",
        needed_from="26.1",
        galaxy_change=GALAXY_CHANGE,
        upstream=[{**UPSTREAM, "kind": "security"}],
    )
    patched = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: doc})).apply_patches(probe)
    assert [(s.kind, s.state) for s in patch_states(patched)] == [("security", "applied"), ("compat", "mismatch")]
    assert "echo '$label' >>" in command_text(patched.parse_command())


MIXED_SECURITY_APPLIED_COMPAT_MISMATCH = security_doc(
    {**QUOTE_LABEL, "kind": "security"},
    {**text_op("absent anchor", "x"), "kind": "compat"},
    kind="mixed",
    needed_from="26.1",
    galaxy_change=GALAXY_CHANGE,
    upstream=[{**UPSTREAM, "kind": "security"}, {**UPSTREAM, "pr": 2, "kind": "compat"}],
    advisory={**ADVISORY, "code": "partial_fix", "kind": "security"},
)


@pytest.mark.parametrize(
    "doc,states",
    [
        pytest.param(
            MIXED_SECURITY_APPLIED_COMPAT_MISMATCH, [("security", "applied"), ("compat", "mismatch")], id="ops"
        ),
        pytest.param(
            security_doc(**ADVISORY_ONLY, advisory={**ADVISORY, "code": "partial_fix"}),
            [("security", "advisory")],
            id="advisory_only",
        ),
    ],
)
def test_provenance_fields_dont_change_evaluation(
    tmp_path: Path, doc: dict[str, Any], states: list[tuple[str, str]]
) -> None:
    with_provenance = {
        **doc,
        "upstream": [{**u, **UPSTREAM_PROVENANCE} for u in doc["upstream"]],
        "provenance": PROVENANCE,
    }
    results = {}
    for name, d in {"plain": doc, "provenance": with_provenance}.items():
        tool = write_tool(tmp_path / name / "probe.xml")
        db = load_db(write_collection(tmp_path / name / "c", {LOCAL_PROBE: d}, codes=CODES))
        results[name] = db.apply_patches(tool)
    plain, provenance = results["plain"], results["provenance"]

    # the file bytes differ, so the digests differ; apart from the upstream entries' provenance, the rest is equal
    def comparable(tool_source: ToolSource) -> list[dict[str, Any]]:
        return [
            {
                **s.model_dump(exclude={"digest", "upstream"}),
                "upstream": [u.model_dump(exclude=set(UPSTREAM_PROVENANCE)) for u in s.upstream],
            }
            for s in patch_states(tool_source)
        ]

    assert [(s.kind, s.state) for s in patch_states(plain)] == states
    assert comparable(provenance) == comparable(plain)
    assert [s.digest for s in patch_states(provenance)] != [s.digest for s in patch_states(plain)]
    # the states carry the upstream entries as the file wrote them
    for state in patch_states(provenance):
        assert all(u.model_dump(include=set(UPSTREAM_PROVENANCE)) == UPSTREAM_PROVENANCE for u in state.upstream)
    # and so does the API form, with nulls for a file without them
    api = patches_as_dicts(plain.patch_state)
    assert api is not None
    plain_upstream = api[0]["upstream"][0]
    assert [plain_upstream[k] for k in ("merge_state", "dropped", "variant")] == [None, None, None]
    assert plain.to_string() == provenance.to_string()
    assert plain.parse_command() == provenance.parse_command()


def compiles_on_python3(command: str | None) -> bool:
    try:
        Template.compile(source=command or "")
        return True
    except Exception:
        return False


def test_python2to3_file_applies_and_compiles_on_python3(tmp_path: Path) -> None:
    tool = write_tool(tmp_path / "py2.xml", PY2_TOOL)
    assert not compiles_on_python3(tool.parse_command())
    patched = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: python2to3_doc(NE_OP)})).apply_patches(tool)
    (state,) = patch_states(patched)
    assert (state.kind, state.state, state.reproducibility, state.reproducibility_doc) == (
        "python2to3",
        "applied",
        "identical",
        PY2TO3_DOC,
    )
    assert "#if $a != 1" in command_text(patched.parse_command())
    assert compiles_on_python3(patched.parse_command())
    assert patched.parse_profile() == "16.01"


def test_python2to3_unit_applies_before_security(tmp_path: Path) -> None:
    tool = write_tool(tmp_path / "py2.xml", PY2_TOOL)
    doc = mixed_python2to3_doc({**QUOTE_LABEL, "kind": "security"}, {**NE_OP, "kind": "python2to3"})
    patched = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: doc})).apply_patches(tool)
    assert [(s.kind, s.state) for s in patch_states(patched)] == [("python2to3", "applied"), ("security", "applied")]
    command = command_text(patched.parse_command())
    assert "echo '$label' >>" in command and "#if $a != 1" in command


def test_python2to3_mismatch_never_blocks_security(tmp_path: Path) -> None:
    tool = write_tool(tmp_path / "py2.xml", PY2_TOOL)
    doc = mixed_python2to3_doc(
        {**QUOTE_LABEL, "kind": "security"}, {**text_op("#if $b <> 1", "#if $b != 1"), "kind": "python2to3"}
    )
    patched = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: doc})).apply_patches(tool)
    states = patch_states(patched)
    assert [(s.kind, s.state) for s in states] == [("python2to3", "mismatch"), ("security", "applied")]
    # the tool still renders through Galaxy's runtime path: nothing for an admin to do
    assert states[0].advisory is None
    assert "echo '$label' >>" in command_text(patched.parse_command())


def test_python2to3_applies_under_the_strictest_cap(tmp_path: Path) -> None:
    tool = write_tool(tmp_path / "py2.xml", PY2_TOOL)
    doc = mixed_python2to3_doc({**QUOTE_LABEL, "kind": "security"}, {**NE_OP, "kind": "python2to3"})
    db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: doc}), reproducibility="identical")
    patched = db.apply_patches(tool)
    states = patch_states(patched)
    assert [(s.kind, s.state) for s in states] == [("python2to3", "applied"), ("security", "advisory")]
    assert (states[0].reproducibility, states[0].reproducibility_doc) == ("identical", None)
    command = command_text(patched.parse_command())
    assert "#if $a != 1" in command and "echo $label >>" in command


# --- a later unit may not undo an earlier one ---

LABEL_VALID = ".//param[@name='label']/sanitizer/valid"
LETTERS = '<valid initial="string.ascii_letters"/>'
DIGITS = '<valid initial="string.digits"/>'
LABEL_PARAM = '<param name="label" type="text" value="x"><sanitizer>%s</sanitizer></param>'
DIGITS_VALID = {"replace_element": {"path": LABEL_VALID, "old": LETTERS, "new": DIGITS, "occurrences": 1}}


def replace_label_param(old: str, new: str) -> dict[str, Any]:
    return {
        "replace_element": {
            "path": "inputs/param[@name='label']",
            "old": LABEL_PARAM % old,
            "new": LABEL_PARAM % new,
            "occurrences": 1,
        }
    }


def security_and_compat_doc(security: list[dict[str, Any]], compat: list[dict[str, Any]]) -> dict[str, Any]:
    return security_doc(
        *[{**op, "kind": "security"} for op in security],
        *[{**op, "kind": "compat"} for op in compat],
        kind="mixed",
        needed_from="26.1",
        galaxy_change=GALAXY_CHANGE,
        upstream=[{**UPSTREAM, "kind": "security"}],
    )


def load_doc(tmp_path: Path, tool: XmlToolSource, doc: dict[str, Any], **kwds: Any) -> ToolSource:
    return load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: doc}), **kwds).apply_patches(tool)


def patched_root(tool_source: ToolSource) -> etree._Element:
    assert isinstance(tool_source, XmlToolSource)
    return tool_source.xml_tree.getroot()


def label_valid(tool_source: ToolSource) -> list[str | None]:
    return [e.get("initial") for e in patched_root(tool_source).findall(LABEL_VALID)]


@pytest.mark.parametrize(
    "compat,detail",
    [
        pytest.param(
            [replace_label_param(DIGITS, LETTERS)],
            "undoes the earlier security unit's op 1: pre",
            id="replaces_the_changed_element",
        ),
        pytest.param(
            [text_op("echo '$label' >>", "printf '%s' $label >>")],
            "undoes the earlier security unit's op 0: neither",
            id="rewrites_the_changed_text",
        ),
        pytest.param(
            [text_op("cat", "cat -"), replace_label_param(DIGITS, LETTERS)],
            "undoes the earlier security unit's op 1: pre",
            id="one_of_several_ops",
        ),
    ],
)
def test_a_later_unit_that_undoes_an_earlier_one_mismatches(
    tmp_path: Path, probe: XmlToolSource, compat: list[dict[str, Any]], detail: str
) -> None:
    patched = load_doc(tmp_path, probe, security_and_compat_doc([QUOTE_LABEL, DIGITS_VALID], compat))
    states = patch_states(patched)
    assert [(s.kind, s.state) for s in states] == [("security", "applied"), ("compat", "mismatch")]
    assert states[1].detail == detail
    # a mismatch like any other: the generated advisory, and the tool keeps the earlier unit's change only
    assert states[1].advisory is not None and states[1].advisory.code == "revision_mismatch"
    assert states[0].detail is None and states[0].advisory is None
    command = command_text(patched.parse_command())
    assert "echo '$label' >>" in command and "cat -" not in command
    assert label_valid(patched) == ["string.digits"]


def test_units_touching_disjoint_elements_apply(tmp_path: Path, probe: XmlToolSource) -> None:
    compat = [text_op("cat", "cat -"), {**ROUND_TRIP_OPS["add_element"]}]
    patched = load_doc(tmp_path, probe, security_and_compat_doc([QUOTE_LABEL, DIGITS_VALID], compat))
    assert [(s.kind, s.state) for s in patch_states(patched)] == [("security", "applied"), ("compat", "applied")]
    command = command_text(patched.parse_command())
    assert "echo '$label' >>" in command and "cat -" in command
    assert label_valid(patched) == ["string.digits"]
    assert len(patched_root(patched).findall(".//param[@type='integer']/validator")) == 3


def test_a_later_unit_that_changes_what_an_earlier_selector_matches_applies(
    tmp_path: Path, probe: XmlToolSource
) -> None:
    # the earlier op still reads as applied, though its selector now matches another element too
    security = {"replace_element": {**DIGITS_VALID["replace_element"], "path": ".//param[@name='label']/sanitizer/*"}}
    add_mapping = {
        "add_element": {
            "parent": ".//param[@name='label']/sanitizer",
            "new": '<mapping initial="none"/>',
            "occurrences": 1,
        }
    }
    patched = load_doc(tmp_path, probe, security_and_compat_doc([security], [add_mapping]))
    states = patch_states(patched)
    assert [(s.kind, s.state) for s in states] == [("security", "applied"), ("compat", "applied")]
    assert states[1].detail is None
    assert label_valid(patched) == ["string.digits"]
    assert patched_root(patched).find(".//param[@name='label']/sanitizer/mapping") is not None


TWO_OUTPUTS_TOOL = PROBE_TOOL.replace(
    '<data name="output1" format="txt"/>',
    '<data name="output1" format="txt"/>\n        <data name="log" format="txt"/>',
)
TABULAR_OUTPUT = {
    "replace_element": {
        "path": "outputs/data",
        "old": '<data name="output1" format="txt"/>',
        "new": '<data name="output1" format="tabular"/>',
        "occurrences": 1,
    }
}


@pytest.mark.parametrize(
    "compat,outputs",
    [
        pytest.param(
            {"add_element": {"parent": "outputs", "new": '<data name="extra" format="txt"/>', "occurrences": 1}},
            ["output1", "log", "extra"],
            id="adds_a_matched_element",
        ),
        pytest.param(
            {
                "remove_element": {
                    "path": "outputs/data[@name='log']",
                    "old": '<data name="log" format="txt"/>',
                    "occurrences": 1,
                }
            },
            ["output1"],
            id="removes_a_matched_element",
        ),
    ],
)
def test_a_later_unit_may_change_how_many_elements_an_earlier_selector_matches(
    tmp_path: Path, compat: dict[str, Any], outputs: list[str]
) -> None:
    tool = write_tool(tmp_path / "two_outputs.xml", TWO_OUTPUTS_TOOL)
    patched = load_doc(tmp_path, tool, security_and_compat_doc([TABULAR_OUTPUT], [compat]))
    assert [(s.kind, s.state) for s in patch_states(patched)] == [("security", "applied"), ("compat", "applied")]
    data = patched_root(patched).findall("outputs/data")
    assert [d.get("name") for d in data] == outputs and data[0].get("format") == "tabular"


def test_a_later_unit_that_adds_a_second_copy_of_the_fixed_text_mismatches(
    tmp_path: Path, probe: XmlToolSource
) -> None:
    # the earlier op wrote its new text once (occurrences: 1); twice, it no longer reads as applied
    second_copy = text_op(
        "cat '$input1' > '$output1' &&", "cat '$input1' > '$output1' && echo '$label' >> '$output1' &&"
    )
    patched = load_doc(tmp_path, probe, security_and_compat_doc([QUOTE_LABEL], [second_copy]))
    states = patch_states(patched)
    assert [(s.kind, s.state) for s in states] == [("security", "applied"), ("compat", "mismatch")]
    assert states[1].detail == "undoes the earlier security unit's op 0: neither"
    assert command_text(patched.parse_command()).count("echo '$label' >>") == 1


@pytest.mark.parametrize(
    "compat,state",
    [
        # every op already in place: the unit reads as already applied, as it does today
        pytest.param([QUOTE_LABEL, DIGITS_VALID], "already_applied", id="the_same_ops"),
        # the later unit edits the element the earlier one changed and keeps that change
        pytest.param(
            [text_op("echo '$label' >> '$output1'", "echo '$label' >> '$output1' && sync")],
            "applied",
            id="edits_the_changed_text_keeping_it",
        ),
        pytest.param(
            [replace_label_param(DIGITS, DIGITS + '<mapping initial="none"/>')],
            "applied",
            id="replaces_the_changed_element_keeping_it",
        ),
    ],
)
def test_a_later_unit_that_keeps_an_earlier_change_is_fine(
    tmp_path: Path, probe: XmlToolSource, compat: list[dict[str, Any]], state: str
) -> None:
    patched = load_doc(tmp_path, probe, security_and_compat_doc([QUOTE_LABEL, DIGITS_VALID], compat))
    states = patch_states(patched)
    assert [(s.kind, s.state) for s in states] == [("security", "applied"), ("compat", state)]
    assert states[1].detail is None
    assert "echo '$label' >>" in command_text(patched.parse_command())
    assert label_valid(patched) == ["string.digits"]


def test_a_security_unit_that_undoes_a_python2to3_unit_mismatches(tmp_path: Path) -> None:
    tool = write_tool(tmp_path / "py2.xml", PY2_TOOL)
    doc = mixed_python2to3_doc(
        {**text_op("#if $a != 1\necho a", "#if not $a == 1\necho a"), "kind": "security"},
        {**NE_OP, "kind": "python2to3"},
    )
    patched = load_doc(tmp_path, tool, doc)
    states = patch_states(patched)
    assert [(s.kind, s.state) for s in states] == [("python2to3", "applied"), ("security", "mismatch")]
    assert states[1].detail == "undoes the earlier python2to3 unit's op 0: neither"
    assert states[1].advisory is not None
    assert (states[1].advisory.code, states[1].advisory.vulnerable) == ("revision_mismatch", "unknown")
    assert "#if $a != 1" in command_text(patched.parse_command())


def test_every_earlier_unit_is_checked_not_only_the_last(tmp_path: Path) -> None:
    tool = write_tool(tmp_path / "py2.xml", PY2_TOOL)
    doc = mixed_python2to3_doc(
        {**QUOTE_LABEL, "kind": "security"},
        {**NE_OP, "kind": "python2to3"},
        {**text_op("#if $a != 1", "#if $a <> 1"), "kind": "compat"},
        needed_from="26.1",
        galaxy_change=GALAXY_CHANGE,
    )
    patched = load_doc(tmp_path, tool, doc)
    states = patch_states(patched)
    assert [(s.kind, s.state) for s in states] == [
        ("python2to3", "applied"),
        ("security", "applied"),
        ("compat", "mismatch"),
    ]
    assert states[2].detail == "undoes the earlier python2to3 unit's op 0: pre"
    command = command_text(patched.parse_command())
    assert "#if $a != 1" in command and "echo '$label' >>" in command


def test_an_already_applied_unit_is_not_undone_either(tmp_path: Path) -> None:
    # the installed tool already holds the security change; a compat unit may not take it out
    tool = write_tool(tmp_path / "fixed.xml", PROBE_TOOL.replace("echo $label >>", "echo '$label' >>"))
    patched = load_doc(
        tmp_path, tool, security_and_compat_doc([QUOTE_LABEL], [text_op("echo '$label' >>", "echo $label >>")])
    )
    states = patch_states(patched)
    assert [(s.kind, s.state) for s in states] == [("security", "already_applied"), ("compat", "mismatch")]
    assert states[1].detail == "undoes the earlier security unit's op 0: pre"
    assert "echo '$label' >>" in command_text(patched.parse_command())


def test_a_unit_left_out_of_the_tree_does_not_hold_later_units(tmp_path: Path, probe: XmlToolSource) -> None:
    # the cap holds the security unit back, so the compat unit edits the unpatched text
    doc = security_and_compat_doc([QUOTE_LABEL], [text_op("echo $label >>", "printf '%s\\n' $label >>")])
    patched = load_doc(tmp_path, probe, doc, reproducibility="rejects_inputs")
    assert [(s.kind, s.state) for s in patch_states(patched)] == [("security", "advisory"), ("compat", "applied")]
    assert "printf '%s\\n' $label >>" in command_text(patched.parse_command())


@pytest.mark.parametrize(
    "op,detail",
    [
        pytest.param(
            text_op("echo '$label' >>", "echo $label >>"), "undoes the earlier first unit's op 0: pre", id="text"
        ),
        pytest.param(
            {
                "remove_element": {
                    "path": ".//param[@name='label']/sanitizer/valid",
                    "old": DIGITS,
                    "occurrences": 1,
                }
            },
            "undoes the earlier first unit's op 1: neither",
            id="removes_the_added_element",
        ),
    ],
)
def test_evaluate_unit_checks_the_earlier_units(probe: XmlToolSource, op: dict[str, Any], detail: str) -> None:
    first = [PatchOp.model_validate(o).body for o in (QUOTE_LABEL, DIGITS_VALID)]
    result = evaluate_unit(probe.xml_tree, first)
    assert result.state == APPLIED and result.tree is not None
    earlier = [patch_engine.EarlierUnit("first", tuple(first))]
    later = evaluate_unit(result.tree, [PatchOp.model_validate(op).body], earlier)
    assert (later.state, later.tree, later.detail) == (MISMATCH, None, detail)
    # without the earlier units the same op applies, as before
    assert evaluate_unit(result.tree, [PatchOp.model_validate(op).body]).state == APPLIED


def test_evaluate_unit_ignores_how_many_elements_an_earlier_selector_matches(probe: XmlToolSource) -> None:
    sanitizer = ".//param[@name='label']/sanitizer"
    digits = {"replace_element": {**DIGITS_VALID["replace_element"], "path": f"{sanitizer}/*"}}
    first = [PatchOp.model_validate(digits).body]
    result = evaluate_unit(probe.xml_tree, first)
    assert result.state == APPLIED and result.tree is not None
    add = {"add_element": {"parent": sanitizer, "new": '<mapping initial="none"/>', "occurrences": 1}}
    earlier = [patch_engine.EarlierUnit("first", tuple(first))]
    later = evaluate_unit(result.tree, [PatchOp.model_validate(add).body], earlier)
    assert (later.state, later.detail) == (APPLIED, None)


def test_an_earlier_remove_element_is_undone_by_putting_it_back(probe: XmlToolSource) -> None:
    remove = [PatchOp.model_validate({"remove_element": {"path": LABEL_VALID, "old": LETTERS, "occurrences": 1}}).body]
    result = evaluate_unit(probe.xml_tree, remove)
    assert result.state == APPLIED and result.tree is not None
    earlier = [patch_engine.EarlierUnit("security", tuple(remove))]
    put_back = {"add_element": {"parent": ".//param[@name='label']/sanitizer", "new": LETTERS, "occurrences": 1}}
    later = evaluate_unit(result.tree, [PatchOp.model_validate(put_back).body], earlier)
    assert (later.state, later.detail) == (MISMATCH, "undoes the earlier security unit's op 0: pre")


# --- remove_element states ---

SEMICOLON = '<add value=";"/>'
SEMICOLON_VALID = f'<valid initial="string.ascii_letters">{SEMICOLON}</valid>'
SEMICOLON_TOOL = PROBE_TOOL.replace(LETTERS, SEMICOLON_VALID)
LABEL_ADD = f"{LABEL_VALID}/add"
# a second text parameter allowing ";" the same way, for ops on both
TWO_SEMICOLONS_TOOL = SEMICOLON_TOOL.replace(
    '<param name="a" type="integer" value="1"/>',
    f'<param name="label2" type="text" value="y"><sanitizer>{SEMICOLON_VALID}</sanitizer></param>\n'
    '        <param name="a" type="integer" value="1"/>',
)
EVERY_ADD = ".//param/sanitizer/valid/add"


def remove_op(path: str, old: str = SEMICOLON, occurrences: int = 1) -> dict[str, Any]:
    return {"remove_element": {"path": path, "old": old, "occurrences": occurrences}}


def remove_element_states(
    tmp_path: Path, content: str, op: dict[str, Any]
) -> tuple[str, UnitResult, list[PatchState], ToolSource]:
    """The op's classification and unit result on a tool with ``content``, and its states loaded from a database."""
    tool = write_tool(tmp_path / "remove" / "tool.xml", content)
    classification = patch_engine.classify(tool.xml_tree.getroot(), PatchOp.model_validate(op).body)
    patched = load_doc(tmp_path, tool, security_doc(op))
    return classification, run(tool, op), patch_states(patched), patched


@pytest.mark.parametrize(
    "content,op,classification,state,detail",
    [
        pytest.param(SEMICOLON_TOOL, remove_op(LABEL_ADD), "pre", "applied", None, id="present"),
        pytest.param(
            SEMICOLON_TOOL.replace(SEMICOLON, ""), remove_op(LABEL_ADD), "post", "already_applied", None, id="removed"
        ),
        pytest.param(
            TWO_SEMICOLONS_TOOL, remove_op(EVERY_ADD, occurrences=2), "pre", "applied", None, id="present_twice"
        ),
        pytest.param(
            TWO_SEMICOLONS_TOOL.replace(SEMICOLON, ""),
            remove_op(EVERY_ADD, occurrences=2),
            "post",
            "already_applied",
            None,
            id="removed_twice",
        ),
        pytest.param(
            TWO_SEMICOLONS_TOOL,
            remove_op(EVERY_ADD, occurrences=1),
            "neither",
            "mismatch",
            "op 0: neither",
            id="present_more_often_than_occurrences",
        ),
        pytest.param(
            SEMICOLON_TOOL,
            remove_op(EVERY_ADD, occurrences=2),
            "neither",
            "mismatch",
            "op 0: neither",
            id="present_less_often_than_occurrences",
        ),
    ],
)
def test_remove_element_states(
    tmp_path: Path, content: str, op: dict[str, Any], classification: str, state: str, detail: str | None
) -> None:
    got, unit, states, patched = remove_element_states(tmp_path, content, op)
    assert got == classification
    assert (unit.state, unit.detail) == (state, detail)
    (patch_state,) = states
    assert (patch_state.state, patch_state.detail) == (state, detail)
    if state == "mismatch":
        assert patch_state.advisory is not None and patch_state.advisory.code == "revision_mismatch"
    expected_adds = content.count(SEMICOLON) if state == "mismatch" else 0
    assert len(patched_root(patched).findall(EVERY_ADD)) == expected_adds


# Selectors that select the tool root in lxml ("././.[1]" reads as selecting it but selects nothing there)
REMOVE_SELECTORS_OF_THE_ROOT = [".", *[s for s in SELECTORS_OF_THE_ROOT if s != "././.[1]"]]


@pytest.mark.parametrize("selector", REMOVE_SELECTORS_OF_THE_ROOT)
def test_remove_element_never_removes_the_tool_root(probe: XmlToolSource, selector: str) -> None:
    # PatchFile refuses such a selector (test_selectors_of_the_root_are_refused_where_the_root_is); built without
    # validation, with old equal to the root itself, the op still reads as neither
    root = probe.xml_tree.getroot()
    assert any(e is root for e in find(root, selector))
    body = patch_model.RemoveElement.model_construct(
        path=selector, old=etree.tostring(root, encoding="unicode", with_tail=False), occurrences=1
    )
    assert patch_engine.classify(root, body) == "neither"
    result = evaluate_unit(probe.xml_tree, [body])
    assert (result.state, result.detail) == (MISMATCH, "op 0: neither")


# The element to remove, edited in the installed tool: ";" is still allowed
DRIFTED_SEMICOLON = '<add value=";" preset="x"/>'
PIPE = '<add value="|"/>'
SEMICOLON_AND_PIPE_TOOL = SEMICOLON_TOOL.replace(SEMICOLON, SEMICOLON + PIPE)
ONLY_SEMICOLON = f"{LABEL_ADD}[@value=';']"


@pytest.mark.parametrize(
    "content,op,classification,state,detail,left",
    [
        pytest.param(
            SEMICOLON_TOOL.replace(SEMICOLON, DRIFTED_SEMICOLON),
            remove_op(LABEL_ADD),
            "neither",
            "mismatch",
            "op 0: neither",
            [";"],
            id="drifted",
        ),
        pytest.param(
            TWO_SEMICOLONS_TOOL.replace(SEMICOLON, DRIFTED_SEMICOLON),
            remove_op(EVERY_ADD, occurrences=2),
            "neither",
            "mismatch",
            "op 0: neither",
            [";", ";"],
            id="drifted_twice",
        ),
        pytest.param(
            TWO_SEMICOLONS_TOOL.replace(SEMICOLON, DRIFTED_SEMICOLON, 1),
            remove_op(EVERY_ADD, occurrences=2),
            "neither",
            "mismatch",
            "op 0: neither",
            [";", ";"],
            id="one_of_two_drifted",
        ),
        pytest.param(
            TWO_SEMICOLONS_TOOL.replace(SEMICOLON, DRIFTED_SEMICOLON, 1),
            remove_op(EVERY_ADD, occurrences=1),
            "pre",
            "mismatch",
            "op 0 is not idempotent",
            [";", ";"],
            id="one_of_two_drifted_once",
        ),
        # the path also selects a sibling: the op removes ";" but still selects "|" once applied
        pytest.param(
            SEMICOLON_AND_PIPE_TOOL,
            remove_op(LABEL_ADD),
            "pre",
            "mismatch",
            "op 0 is not idempotent",
            [";", "|"],
            id="broad_path",
        ),
        pytest.param(
            SEMICOLON_AND_PIPE_TOOL, remove_op(ONLY_SEMICOLON), "pre", "applied", None, ["|"], id="precise_path"
        ),
        pytest.param(
            SEMICOLON_AND_PIPE_TOOL.replace(SEMICOLON, ""),
            remove_op(ONLY_SEMICOLON),
            "post",
            "already_applied",
            None,
            ["|"],
            id="precise_path_removed",
        ),
        # the limit: a path selecting nothing reads as removed, though here it never matched the tool
        pytest.param(
            SEMICOLON_TOOL,
            remove_op(".//param[@name='lable']/sanitizer/valid/add"),
            "post",
            "already_applied",
            None,
            [";"],
            id="path_selects_nothing",
        ),
    ],
)
def test_remove_element_needs_a_path_selecting_only_what_it_removes(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    content: str,
    op: dict[str, Any],
    classification: str,
    state: str,
    detail: str | None,
    left: list[str],
) -> None:
    with caplog.at_level(logging.DEBUG, logger="galaxy.tool_util.patches"):
        got, unit, states, patched = remove_element_states(tmp_path, content, op)
    assert got == classification
    assert (unit.state, unit.detail) == (state, detail)
    (patch_state,) = states
    assert (patch_state.state, patch_state.detail) == (state, detail)
    assert [e.get("value") for e in patched_root(patched).findall(EVERY_ADD)] == left
    logged = [(r.levelname, r.getMessage()) for r in caplog.records if "patch_probe" in r.getMessage()]
    where = f"test-patches:patches/{LOCAL_PROBE}"
    if state == "mismatch":
        assert patch_state.advisory is not None and patch_state.advisory.code == "revision_mismatch"
        assert (
            "WARNING",
            f"tool patches: _local/patch_probe/1.0+galaxy0 security patch mismatch from {where}: {detail}",
        ) in logged
    else:
        assert patch_state.advisory is None
        assert [level for level, _ in logged] == ["INFO" if state == "applied" else "DEBUG"]


def test_remove_element_selector_count_still_counts_what_a_removal_takes_with_it(probe: XmlToolSource) -> None:
    # the path selects the sanitizer and the element inside it; removing the sanitizer takes both
    sanitizer = f"<sanitizer>{LETTERS}</sanitizer>"
    result = run(probe, remove_op(".//param[@name='label']//*", old=sanitizer))
    assert (result.state, result.detail) == (MISMATCH, "op 0 selector matched 2 elements before and 0 after")


@pytest.mark.parametrize(
    "path,state,detail",
    [
        pytest.param(LABEL_ADD, MISMATCH, "op 0 is not idempotent", id="path_selects_the_added_element"),
        pytest.param(ONLY_SEMICOLON, APPLIED, None, id="precise_path"),
    ],
)
def test_a_unit_adding_what_its_own_removal_path_selects(
    tmp_path: Path, path: str, state: str, detail: str | None
) -> None:
    tool = write_tool(tmp_path / "remove" / "tool.xml", SEMICOLON_TOOL)
    result = run(tool, remove_op(path), {"add_element": {"parent": LABEL_VALID, "new": PIPE, "occurrences": 1}})
    assert (result.state, result.detail) == (state, detail)


@pytest.mark.parametrize(
    "content,security,security_state,compat_state,detail,left",
    [
        # once the earlier op removed ";", its path selects the added "|": it no longer reads as removed
        pytest.param(
            SEMICOLON_TOOL,
            remove_op(LABEL_ADD),
            "applied",
            "mismatch",
            "undoes the earlier security unit's op 0: neither",
            [],
            id="applied",
        ),
        pytest.param(
            SEMICOLON_TOOL.replace(SEMICOLON, ""),
            remove_op(LABEL_ADD),
            "already_applied",
            "mismatch",
            "undoes the earlier security unit's op 0: neither",
            [],
            id="already_applied",
        ),
        pytest.param(SEMICOLON_TOOL, remove_op(ONLY_SEMICOLON), "applied", "applied", None, ["|"], id="precise_path"),
    ],
)
def test_a_later_unit_adding_what_an_earlier_removal_path_selects(
    tmp_path: Path,
    content: str,
    security: dict[str, Any],
    security_state: str,
    compat_state: str,
    detail: str | None,
    left: list[str],
) -> None:
    tool = write_tool(tmp_path / "remove" / "tool.xml", content)
    add_pipe = {"add_element": {"parent": LABEL_VALID, "new": PIPE, "occurrences": 1}}
    patched = load_doc(tmp_path, tool, security_and_compat_doc([security], [add_pipe]))
    states = patch_states(patched)
    assert [(s.kind, s.state) for s in states] == [("security", security_state), ("compat", compat_state)]
    assert states[1].detail == detail
    assert [e.get("value") for e in patched_root(patched).findall(EVERY_ADD)] == left


def test_reproducibility_cap_demotes_to_advisory(tmp_path: Path, probe: XmlToolSource) -> None:
    db = load_db(
        write_collection(tmp_path / "c", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}), reproducibility="rejects_inputs"
    )
    assert db.apply_patches(probe) is probe
    (state,) = patch_states(probe)
    assert state.state == "advisory" and state.advisory is not None
    assert (state.advisory.code, state.advisory.action, state.advisory.level) == (
        "reproducibility_above_cap",
        "enable_policy",
        "must_fix",
    )
    assert "unusual_inputs" in (state.advisory.message or "")
    assert "echo $label >>" in command_text(probe.parse_command())


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("path", ["requirements/requirement", "requirements/*", "*/requirement"])
def test_dependency_changes_policy(tmp_path: Path, enabled: bool, path: str) -> None:
    tool = write_tool(tmp_path / "req.xml", REQUIREMENT_TOOL)
    op = {"replace_element": {**REQUIREMENT_OP["replace_element"], "path": path}}
    doc = security_doc(op, reproducibility="ordinary_inputs", changes_dependencies=True)
    db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: doc}), dependency_changes=enabled)
    result = db.apply_patches(tool)
    (state,) = patch_states(result)
    if enabled:
        assert state.state == "applied" and state.changes_dependencies
        assert 'version="1.1"' in result.to_string()
    else:
        assert result is tool
        assert state.state == "advisory" and state.advisory is not None
        assert state.advisory.code == "dependency_changes_disabled"


CONTAINER_TYPE_TOOL = PROBE_TOOL.replace(
    '<param name="c" type="integer" value="3"/>',
    '<param name="c" type="integer" value="3"/>\n        <param name="container_type" type="text" value="docker"/>',
)
# an op on a parameter whose name holds a dependency tag: it doesn't change the tool's dependencies
CONTAINER_TYPE_OP = {
    "replace_element": {
        "path": "inputs/param[@name='container_type']",
        "old": '<param name="container_type" type="text" value="docker"/>',
        "new": '<param name="container_type" type="text" value="docker"><validator type="regex">[a-z]+</validator></param>',
        "occurrences": 1,
    }
}


def test_a_selector_naming_a_dependency_tag_in_a_predicate_doesnt_change_dependencies(tmp_path: Path) -> None:
    tool = write_tool(tmp_path / "container_type.xml", CONTAINER_TYPE_TOOL)
    doc = security_doc(CONTAINER_TYPE_OP)
    # the site's refusal of dependency changes doesn't hold it back
    result = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: doc}), dependency_changes=False).apply_patches(tool)
    (state,) = patch_states(result)
    assert (state.state, state.changes_dependencies) == ("applied", False)
    with pytest.raises(ValidationError, match="changes_dependencies must be False for these ops"):
        PatchFile.model_validate(security_doc(CONTAINER_TYPE_OP, changes_dependencies=True))


def test_a_mixed_file_compat_op_may_name_a_dependency_tag_in_a_predicate() -> None:
    PatchFile.model_validate(
        security_doc(
            {**QUOTE_LABEL, "kind": "security"},
            {**CONTAINER_TYPE_OP, "kind": "compat"},
            kind="mixed",
            needed_from="26.1",
            galaxy_change=GALAXY_CHANGE,
            upstream=[{**UPSTREAM, "kind": "security"}],
        )
    )


def test_dependency_changes_apply_by_default(tmp_path: Path) -> None:
    # Matches the tool_patch_dependency_changes default in Galaxy's config schema.
    tool = write_tool(tmp_path / "req.xml", REQUIREMENT_TOOL)
    doc = security_doc(REQUIREMENT_OP, reproducibility="ordinary_inputs", changes_dependencies=True)
    root = write_collection(tmp_path / "c", {LOCAL_PROBE: doc})
    for db in (load_db(root), ToolPatchDatabase([patch_collection.PatchCollection(str(root))])):
        assert [s.state for s in patch_states(db.apply_patches(tool))] == ["applied"]


@pytest.mark.parametrize(
    "doc,message",
    [
        pytest.param(
            security_doc(REQUIREMENT_OP, reproducibility="ordinary_inputs"),
            "changes_dependencies must be True for these ops",
            id="op_without_flag",
        ),
        pytest.param(
            security_doc(QUOTE_LABEL, changes_dependencies=True),
            "changes_dependencies must be False for these ops",
            id="flag_without_op",
        ),
        pytest.param(
            security_doc(
                {**QUOTE_LABEL, "kind": "security"},
                {**REQUIREMENT_OP, "kind": "compat"},
                kind="mixed",
                needed_from="26.1",
                galaxy_change=GALAXY_CHANGE,
                upstream=[],
            ),
            "compat ops in a mixed file can't touch dependencies",
            id="mixed_compat_op",
        ),
        pytest.param(
            security_doc(
                ops=None, reproducibility=None, reproducibility_doc=None, advisory=ADVISORY, changes_dependencies=False
            ),
            "an advisory-only file can't carry ['changes_dependencies']",
            id="advisory_only",
        ),
    ],
)
def test_dependency_rules_name_the_flag(doc: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=re.escape(message)):
        PatchFile.model_validate(doc)


def test_dependency_changes_disabled_advisory_message_and_log(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    tool = write_tool(tmp_path / "req.xml", REQUIREMENT_TOOL)
    doc = security_doc(REQUIREMENT_OP, reproducibility="ordinary_inputs", changes_dependencies=True)
    db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: doc}), dependency_changes=False)
    with caplog.at_level(logging.WARNING, logger="galaxy.tool_util.patches"):
        (state,) = patch_states(db.apply_patches(tool))
    assert state.advisory is not None
    assert (state.advisory.code, state.advisory.level, state.advisory.action) == (
        "dependency_changes_disabled",
        "must_fix",
        "enable_policy",
    )
    assert state.advisory.message == (
        "A patch exists but changes this tool's dependencies, and this site sets "
        "tool_patch_dependency_changes to false, so it was not applied."
    )
    logged = "tool patches: _local/patch_probe/1.0+galaxy0 security advisory dependency_changes_disabled from "
    assert any(r.getMessage().startswith(logged) for r in caplog.records)


def test_the_dependency_policy_is_in_the_states_and_summary(tmp_path: Path) -> None:
    tool = write_tool(tmp_path / "req.xml", REQUIREMENT_TOOL)
    doc = security_doc(REQUIREMENT_OP, reproducibility="ordinary_inputs", changes_dependencies=True)
    root = write_collection(tmp_path / "c", {LOCAL_PROBE: doc})
    (as_dict,) = patches_as_dicts(load_db(root).apply_patches(tool).patch_state) or []
    assert (as_dict["state"], as_dict["changes_dependencies"]) == ("applied", True)
    for enabled in (True, False):
        summary = load_db(root, dependency_changes=enabled).collections_summary().model_dump(mode="json")
        assert summary["policy"] == {"reproducibility": "ordinary_inputs", "dependency_changes": enabled}


# "requirements" in the sense of dependencies was renamed with no aliases: nothing with the old names was released.
@pytest.mark.parametrize(
    "module,name",
    [
        pytest.param(patch_model, "op_touches_requirements", id="op_touches_requirements"),
        pytest.param(patch_xmlutil, "selector_reaches_requirements", id="selector_reaches_requirements"),
        pytest.param(patch_xmlutil, "fragment_touches_requirements", id="fragment_touches_requirements"),
        pytest.param(patch_xmlutil, "REQUIREMENT_TAGS", id="REQUIREMENT_TAGS"),
        pytest.param(patch_codes, "REQUIREMENT_CHANGES_DISABLED", id="REQUIREMENT_CHANGES_DISABLED"),
    ],
)
def test_the_old_requirement_names_are_gone(module: Any, name: str) -> None:
    assert not hasattr(module, name)


def test_the_old_requirement_fields_and_code_are_gone() -> None:
    assert "changes_requirements" not in patch_model.PatchFile.model_fields
    assert "changes_requirements" not in patch_model.PatchState.model_fields
    assert set(patch_model.PatchPolicy.model_fields) == {"reproducibility", "dependency_changes"}
    assert set(patch_codes.GENERATED_CODES) == {
        "reproducibility_above_cap",
        "dependency_changes_disabled",
        "revision_mismatch",
    }


def test_the_old_policy_name_is_not_read() -> None:
    # like any pydantic model by default, the policy ignores a key it doesn't have; the loader has no such keyword
    assert patch_model.PatchPolicy.model_validate({"requirement_changes": False}).dependency_changes is True
    with pytest.raises(TypeError, match="requirement_changes"):
        load_tool_patch_database([], requirement_changes=False)  # type: ignore[call-arg]


# A patch file's changes_requirements is a key this Galaxy doesn't know: ignored and named like any other, so
# changes_dependencies reads False and the file's rules decide.
def test_the_old_flag_on_ops_that_change_dependencies_rejects_the_file(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    doc = security_doc(REQUIREMENT_OP, reproducibility="ordinary_inputs", changes_requirements=True)
    with pytest.raises(ValidationError, match=re.escape("changes_dependencies must be True for these ops")):
        PatchFile.model_validate(doc)
    db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: doc}))
    with caplog.at_level(logging.ERROR, logger="galaxy.tool_util.patches"):
        refusal(db, write_tool(tmp_path / "req.xml", REQUIREMENT_TOOL))
    (error,) = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert "is invalid, skipped" in error and "changes_dependencies must be True for these ops" in error


@pytest.mark.parametrize(
    "doc",
    [
        pytest.param(security_doc(QUOTE_LABEL, changes_requirements=True), id="true_on_other_ops"),
        pytest.param(security_doc(QUOTE_LABEL, changes_requirements=False), id="false_on_other_ops"),
        pytest.param(
            security_doc(
                ops=None, reproducibility=None, reproducibility_doc=None, advisory=ADVISORY, changes_requirements=False
            ),
            id="advisory_only",
        ),
    ],
)
def test_the_old_flag_is_otherwise_ignored_and_named(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, doc: dict[str, Any]
) -> None:
    patch = PatchFile.model_validate(doc)
    assert (patch.changes_dependencies, patch.ignored) == (False, ["changes_requirements"])
    db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: doc}))
    with caplog.at_level(logging.WARNING, logger="galaxy.tool_util.patches"):
        db.apply_patches(write_tool(tmp_path / "probe.xml"))
    assert ignored_warnings(caplog) == [("WARNING", ignored_line(f"patches/{LOCAL_PROBE}", "changes_requirements"))]


def test_policy_and_series_change_the_digest(tmp_path: Path) -> None:
    root = write_collection(tmp_path / "c", {LOCAL_PROBE: security_doc(QUOTE_LABEL)})
    configs: list[dict[str, Any]] = [
        {},
        {"reproducibility": "rejects_inputs"},
        {"dependency_changes": False},
        {"galaxy_series": "26.1"},
    ]
    digests = {load_db(root, **config).digest_for(LOCAL_KEY) for config in configs}
    assert len(digests) == len(configs) and None not in digests
    tokens = {load_db(root, **config).token() for config in configs}
    assert len(tokens) == len(configs)


def test_digests_follow_file_content(tmp_path: Path) -> None:
    root = write_collection(tmp_path / "c", {LOCAL_PROBE: security_doc(QUOTE_LABEL)})
    db = load_db(root)
    before = (db.digest_for(LOCAL_KEY), db.collections_summary().collections[0].digest, db.token())
    write_collection(root, {LOCAL_PROBE: security_doc(QUOTE_LABEL, reproducibility_doc="Other doc.")})
    db = load_db(root)
    after = (db.digest_for(LOCAL_KEY), db.collections_summary().collections[0].digest, db.token())
    assert all(b != a for b, a in zip(before, after))


def test_collection_digest_ignores_declared_digest(tmp_path: Path) -> None:
    declared = write_collection(tmp_path / "a", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}, extra={"digest": "0" * 64})
    plain = write_collection(tmp_path / "b", {LOCAL_PROBE: security_doc(QUOTE_LABEL)})
    (summary,) = load_db(declared).collections_summary().collections
    assert (summary.name, summary.version) == ("test-patches", "2026.11.25")
    assert summary.digest != "0" * 64
    assert summary.digest == load_db(plain).collections_summary().collections[0].digest


def test_applied_patch_logs_at_info(tmp_path: Path, probe: XmlToolSource, caplog: pytest.LogCaptureFixture) -> None:
    root = write_collection(tmp_path / "c", {LOCAL_PROBE: security_doc(QUOTE_LABEL)})
    with caplog.at_level(logging.DEBUG, logger="galaxy.tool_util.patches"):
        patched = load_db(root).apply_patches(probe)
    (state,) = patch_states(patched)
    assert state.state == "applied"
    levels = {r.levelname for r in caplog.records if "patch_probe" in r.getMessage()}
    assert levels == {"INFO"}


DRILL_DOWN_OLD = '<param name="parameter" type="drill_down" from_file="drill_down_options.xml"/>'
DRILL_DOWN_NEW = """<param name="parameter" type="drill_down">
    <options>
        <option name="Heading 1" value="heading1">
            <option name="Option 1" value="option1"/>
            <option name="Option 2" value="option2"/>
        </option>
        <option name="Option 3" value="option3"/>
    </options>
</param>"""
DRILL_DOWN_MACROS = """<macros>
    <xml name="simple_text_output">
        <outputs>
            <data name="output" format="txt"/>
        </outputs>
    </xml>
</macros>
"""
DRILL_DOWN_FROM_FILE_TOOL = f"""<tool id="drill_down_from_file" name="drill_down_from_file" version="1.0.0">
    <macros>
        <import>macros.xml</import>
    </macros>
    <command><![CDATA[
echo "parameter: $parameter" > '$output'
    ]]></command>
    <inputs>
        {DRILL_DOWN_OLD}
    </inputs>
    <expand macro="simple_text_output"/>
</tool>
"""


def test_drill_down_from_file_compat(tmp_path: Path) -> None:
    """A compat op inlines a deprecated from_file drill_down's options into a tool that imports macros."""
    tool_dir = tmp_path / "tools"
    tool_dir.mkdir()
    (tool_dir / "macros.xml").write_text(DRILL_DOWN_MACROS)
    tool_file = tool_dir / "drill_down_from_file.xml"
    tool_file.write_text(DRILL_DOWN_FROM_FILE_TOOL)
    tool = get_tool_source(str(tool_file))
    op = {
        "replace_element": {
            "path": "inputs/param[@name='parameter']",
            "old": DRILL_DOWN_OLD,
            "new": DRILL_DOWN_NEW,
            "occurrences": 1,
        }
    }
    doc = compat_doc(op, reproducibility_reason="options inlined verbatim from the options file")
    root = write_collection(tmp_path / "c", {"_local/drill_down_from_file/1.0.0.yml": doc})

    patched = load_db(root, galaxy_series="26.1").apply_patches(tool)

    assert states_of(patched) == ["applied"]
    assert "from_file=" not in patched.to_string()
    # the expanded macro output is kept
    assert '<data name="output" format="txt"/>' in patched.to_string()
    assert patched.macro_paths == tool.macro_paths and patched.macro_paths
    (page,) = patched.parse_input_pages().page_sources
    (param,) = page.parse_input_sources()
    options = param.parse_drill_down_static_options()
    assert options is not None
    assert [o["value"] for o in options[0]["options"]] == ["option1", "option2"]


@dataclass
class IdentifierInput:
    element_identifier: str
    safe_element_identifier: str


CLEAN_IDENTIFIER_HELPER = (
    "#import re\n"
    "#def clean_identifier($identifier)\n"
    "#return re.sub('[^A-Za-z0-9._-]', '_', str($identifier))\n"
    "#end def\n"
)


def test_identifier_helper_fixture(tmp_path: Path) -> None:
    tool = get_tool_source(functional_test_tool_path("identifier_single_unsanitized.xml"))
    ops = [
        text_op("echo 'identifier ", CLEAN_IDENTIFIER_HELPER + "echo 'identifier "),
        text_op(
            "'identifier $input1.element_identifier'", "'identifier ${clean_identifier($input1.element_identifier)}'"
        ),
    ]
    db = load_db(
        write_collection(tmp_path / "c", {"_local/identifier_single_unsanitized/1.0.0.yml": security_doc(*ops)})
    )

    patched = db.apply_patches(tool)

    assert states_of(patched) == ["applied"]
    command = patched.parse_command()
    assert command is not None and command.count("#def clean_identifier") == 1
    input1 = IdentifierInput(element_identifier="a b;c", safe_element_identifier="x")
    rendered = fill_template(command, context={"input1": input1})
    assert "echo 'identifier a_b_c' > 'output1'" in rendered
    assert db.apply_patches(patched) is patched
    assert states_of(patched) == ["already_applied"]


@pytest.mark.parametrize(
    "variant,expected",
    [
        ("vulnerable", [("applied", "partial_fix")]),
        ("fixed", [("already_applied", None)]),
        ("drifted", [("mismatch", "revision_mismatch"), ("advisory", "partial_fix")]),
    ],
)
def test_ops_with_advisory_display(tmp_path: Path, variant: str, expected: list[tuple[str, str | None]]) -> None:
    content = {
        "vulnerable": PROBE_TOOL,
        "fixed": PROBE_TOOL.replace("echo $label", "echo '$label'"),
        "drifted": PROBE_TOOL.replace("echo $label", 'echo "$label"'),
    }[variant]
    tool = write_tool(tmp_path / "t.xml", content)
    doc = security_doc(QUOTE_LABEL, advisory={**ADVISORY, "code": "partial_fix"})
    result = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: doc})).apply_patches(tool)
    assert [(s.state, s.advisory.code if s.advisory else None) for s in patch_states(result)] == expected


def test_mismatch_suggests_revision_update(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    tool = write_tool(tmp_path / "t.xml", PROBE_TOOL.replace("echo $label", 'echo "$label"'))
    db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}))
    with caplog.at_level(logging.DEBUG, logger="galaxy.tool_util.patches"):
        assert db.apply_patches(tool) is tool
    (state,) = patch_states(tool)
    assert state.state == "mismatch" and state.detail and state.advisory is not None
    assert (state.advisory.code, state.advisory.action, state.advisory.vulnerable) == (
        "revision_mismatch",
        "update_revision",
        "unknown",
    )
    assert "latest installable revision" in (state.advisory.message or "")
    assert any(r.levelno == logging.WARNING and "mismatch" in r.getMessage() for r in caplog.records)


def test_advisory_only_file_uses_codes_table(tmp_path: Path, probe: XmlToolSource) -> None:
    doc = security_doc(**ADVISORY_ONLY, advisory={**ADVISORY, "code": "partial_fix"})
    db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: doc}, codes=CODES))
    assert db.apply_patches(probe) is probe
    (state,) = patch_states(probe)
    assert state.state == "advisory" and state.advisory is not None
    assert (state.advisory.level, state.advisory.message, state.advisory.vulnerable) == (
        "must_fix",
        "Upgrade to 1.0+galaxy1 or later.",
        True,
    )


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("kind: [", id="yaml_syntax"),
        pytest.param(yaml.safe_dump(security_doc(QUOTE_LABEL, kind="bogus")), id="schema"),
        pytest.param(
            yaml.safe_dump(
                security_doc(**ADVISORY_ONLY, advisory={**ADVISORY, "code": "partial_fix", "expanded_sha256": "0" * 64})
            ),
            id="expanded_sha256_outside_override",
        ),
        pytest.param(yaml.safe_dump(security_doc({**QUOTE_LABEL, "note": "x"})), id="unknown_key_in_op"),
        pytest.param(
            yaml.safe_dump(security_doc(QUOTE_LABEL, checks=[{"absent": {**ABSENT_BODY, "pattern": "echo ("}}])),
            id="invalid_check",
        ),
        pytest.param(yaml.safe_dump({**security_doc(QUOTE_LABEL), "kind": None}), id="no_kind"),
        pytest.param(yaml.safe_dump(security_doc({"future_op": {"path": "command"}})), id="later_op_type"),
        pytest.param(
            yaml.safe_dump(security_doc(QUOTE_LABEL, checks=[ABSENT_CHECK, {"future_check": {"path": "command"}}])),
            id="later_check_type",
        ),
        pytest.param(
            yaml.safe_dump(security_doc(QUOTE_LABEL, checks=[{"absent": {**ABSENT_BODY, "future": True}}])),
            id="later_check_key",
        ),
        pytest.param(
            yaml.safe_dump({**MIXED_SECURITY_AND_COMPAT, "needed_from": None}), id="mixed_file_with_security_ops"
        ),
        pytest.param(
            yaml.safe_dump({**MIXED_WITHOUT_SECURITY_OPS, "ops": [{**QUOTE_LABEL, "kind": "compat"}, NE_OP]}),
            id="mixed_file_with_an_op_of_no_kind",
        ),
        pytest.param(
            yaml.safe_dump(compat_doc({**QUOTE_LABEL, "kind": "security"})), id="compat_file_with_a_security_op"
        ),
        pytest.param(
            yaml.safe_dump({**MIXED_WITHOUT_SECURITY_OPS, "ops": [{**QUOTE_LABEL, "kind": "compat"}, None]}),
            id="mixed_file_with_a_null_op",
        ),
        pytest.param(yaml.safe_dump(security_doc(QUOTE_LABEL)) + "metadata: !!bool maybe\n", id="tag_misfits_value"),
        pytest.param("[]", id="not_a_mapping"),
    ],
)
def test_an_invalid_file_that_may_be_security_keeps_the_tool_from_loading(
    tmp_path: Path, probe: XmlToolSource, content: str, caplog: pytest.LogCaptureFixture
) -> None:
    db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: content}, codes=CODES))
    with caplog.at_level(logging.ERROR, logger="galaxy.tool_util.patches"):
        assert refusal(db, probe) == refusal_line()
        # and again, when the file is already known not to load
        assert refusal(db, probe) == refusal_line()
    assert probe.patch_state is None
    assert len([r for r in caplog.records if LOCAL_PROBE in r.getMessage() and r.levelno == logging.ERROR]) == 1
    # only that tool version
    other = write_tool(tmp_path / "other" / "probe.xml", PROBE_TOOL.replace("1.0+galaxy0", "1.1+galaxy0"))
    assert db.apply_patches(other) is other


@pytest.mark.parametrize("change", ["removed", "edited"])
def test_a_file_that_changed_since_startup_keeps_the_tool_from_loading(
    tmp_path: Path, probe: XmlToolSource, change: str
) -> None:
    root = write_collection(tmp_path / "c", {LOCAL_PROBE: security_doc(QUOTE_LABEL)})
    db = load_db(root)
    assert db.tool_digest(LOCAL_KEY) is not None
    patch_file = root / "patches" / LOCAL_PROBE
    if change == "removed":
        patch_file.unlink()
    else:
        patch_file.write_text(patch_file.read_text() + "# edited\n")
    assert refusal(db, probe) == refusal_line()


def test_a_security_file_replaced_by_a_compat_file_since_startup_keeps_the_tool_from_loading(
    tmp_path: Path, probe: XmlToolSource
) -> None:
    root = write_collection(tmp_path / "c", {LOCAL_PROBE: security_doc(QUOTE_LABEL)})
    db = load_db(root)
    assert db.tool_digest(LOCAL_KEY) is not None
    (root / "patches" / LOCAL_PROBE).write_text(yaml.safe_dump(compat_doc(QUOTE_LABEL)))
    assert refusal(db, probe) == refusal_line()


def test_a_compat_file_removed_since_startup_does_not_keep_the_tool_from_loading(
    tmp_path: Path, probe: XmlToolSource
) -> None:
    root = write_collection(tmp_path / "c", {LOCAL_PROBE: compat_doc(QUOTE_LABEL)})
    db = load_db(root)
    assert db.tool_digest(LOCAL_KEY) is not None
    (root / "patches" / LOCAL_PROBE).unlink()
    assert db.apply_patches(probe) is probe


def test_a_compat_file_that_changed_since_startup_does_not_keep_the_tool_from_loading(
    tmp_path: Path, probe: XmlToolSource, caplog: pytest.LogCaptureFixture
) -> None:
    root = write_collection(tmp_path / "c", {LOCAL_PROBE: compat_doc(QUOTE_LABEL)})
    db = load_db(root)
    assert db.tool_digest(LOCAL_KEY) is not None
    patch_file = root / "patches" / LOCAL_PROBE
    patch_file.write_text(patch_file.read_text() + "# edited\n")
    with caplog.at_level(logging.ERROR, logger="galaxy.tool_util.patches"):
        assert db.apply_patches(probe) is probe
    assert "restart Galaxy to use it" in caplog.text


@pytest.mark.parametrize("sha256", ["this_content", "uppercase", "truncated", "other_content", None])
def test_a_broken_override_keeps_the_tool_it_is_for_from_loading(tmp_path: Path, sha256: str | None) -> None:
    tool = shed_repo_tool(tmp_path)
    this_content = sha256_text(tool.to_string())
    expanded = {
        "this_content": this_content,
        "uppercase": this_content.upper(),
        "truncated": this_content[:-1],
        "other_content": "0" * 64,
    }
    advisory = {**ADVISORY, "expanded_sha256": expanded[sha256]} if sha256 else ADVISORY
    broken = security_doc({**OVERRIDE_OP, "note": "x"}, advisory=advisory)
    files = {OVERRIDE_REL: broken, f"{SHED_PROBE}.yml": security_doc(QUOTE_LABEL)}
    db = load_db(write_collection(tmp_path / "c", files))

    if sha256 == "other_content":
        # the override isn't for this tool, so the version file supplies its patch
        assert states_of(db.apply_patches(tool, guid=SHED_GUID)) == ["applied"]
    else:
        # the version file isn't used in its place: it was not written for this changeset
        assert refusal(db, tool, guid=SHED_GUID) == refusal_line(OVERRIDE_REL, key=SHED_PROBE)


@pytest.mark.parametrize(
    "doc",
    [
        pytest.param(compat_doc({**QUOTE_LABEL, "note": "x"}), id="compat"),
        pytest.param(
            {
                **MIXED_WITHOUT_SECURITY_OPS,
                "ops": [{**QUOTE_LABEL, "kind": "compat", "note": "x"}, {**NE_OP, "kind": "python2to3"}],
            },
            id="mixed_without_security_ops",
        ),
        pytest.param(compat_doc(QUOTE_LABEL, checks=[ABSENT_CHECK]), id="compat_with_checks"),
        pytest.param(python2to3_doc({**NE_OP, "note": "x"}), id="python2to3"),
    ],
)
def test_an_invalid_compat_or_python2to3_file_loads_the_tool_unpatched(
    tmp_path: Path, probe: XmlToolSource, doc: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: doc}))
    with caplog.at_level(logging.ERROR, logger="galaxy.tool_util.patches"):
        assert db.apply_patches(probe) is probe
    assert probe.patch_state is not None and probe.patch_state.digest is not None
    assert states_of(probe) == []
    assert any(LOCAL_PROBE in r.getMessage() for r in caplog.records if r.levelno == logging.ERROR)


# --- metadata this Galaxy doesn't know ---


def ignored_warnings(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    return [(r.levelname, r.getMessage()) for r in caplog.records if "doesn't know" in r.getMessage()]


def ignored_line(rel: str, names: str, collection: str = "test-patches") -> str:
    return f"tool patches: {collection}: {rel} has what this Galaxy doesn't know, ignored: {names}"


@pytest.mark.parametrize(
    "fields,names",
    [
        pytest.param({"reviewed_by": "someone"}, "reviewed_by", id="top_level"),
        pytest.param({"upstream": [{**UPSTREAM, "note": "x"}]}, "upstream[0].note", id="upstream"),
        pytest.param(
            {"advisory": {**ADVISORY, "code": "partial_fix", "severity": "high"}}, "advisory.severity", id="advisory"
        ),
        pytest.param(
            {"advisory": {**ADVISORY, "code": "partial_fix", "action": "escalate"}},
            "advisory.action 'escalate' (read as 'info')",
            id="advisory_action",
        ),
        pytest.param(
            {"checks": PASSING_CHECKS, "reviewed_by": "someone", "upstream": [{**UPSTREAM, "note": "x"}]},
            "reviewed_by, upstream[0].note",
            id="several_beside_checks",
        ),
    ],
)
def test_file_with_unknown_metadata_applies_with_one_warning(
    tmp_path: Path, fields: dict[str, Any], names: str, caplog: pytest.LogCaptureFixture
) -> None:
    db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: security_doc(QUOTE_LABEL, **fields)}, codes=CODES))
    with caplog.at_level(logging.WARNING, logger="galaxy.tool_util.patches"):
        patched = db.apply_patches(write_tool(tmp_path / "tools" / "probe.xml"))
        again = db.apply_patches(write_tool(tmp_path / "other" / "probe.xml"))
    for tool in (patched, again):
        assert states_of(tool) == ["applied"]
        assert "echo '$label' >>" in command_text(tool.parse_command())
    assert ignored_warnings(caplog) == [("WARNING", ignored_line(f"patches/{LOCAL_PROBE}", names))]


def test_file_with_checks_applies_without_a_warning(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    doc = security_doc(QUOTE_LABEL, checks=PASSING_CHECKS)
    db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: doc}, codes=CODES))
    with caplog.at_level(logging.WARNING, logger="galaxy.tool_util.patches"):
        patched = db.apply_patches(write_tool(tmp_path / "tools" / "probe.xml"))
    assert [(s.state, s.checks) for s in patch_states(patched)] == [("applied", "passed")]
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING] == []


def test_site_file_with_unknown_metadata_still_supplies_its_patch(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    fixture = (GUARD_FIXTURES / "identifier_single_unsanitized" / "patches" / GUARD_REL).read_text()
    site = write_collection(tmp_path / "site", {GUARD_REL: f"{fixture}reviewed_by: someone\n"}, name="site")
    public = write_collection(tmp_path / "public", {GUARD_REL: fixture}, name="public")
    tool = get_tool_source(functional_test_tool_path("identifier_single_unsanitized.xml"))

    with caplog.at_level(logging.INFO, logger="galaxy.tool_util.patches"):
        patched = load_db(site, public).apply_patches(tool)

    (state,) = patch_states(patched)
    assert (state.collection.name, state.state) == ("site", "applied")
    assert shadowed_of(state) == refs("public")
    assert "$clean_identifier" in command_text(patched.parse_command())
    assert ignored_warnings(caplog) == [("WARNING", ignored_line(f"patches/{GUARD_REL}", "reviewed_by", "site"))]
    assert not [r for r in caplog.records if "loads unpatched" in r.getMessage()]


@pytest.mark.parametrize(
    "fields,names",
    [
        pytest.param(
            {"upstream": [{k: v for k, v in UPSTREAM.items() if k != "pr"}]},
            "upstream[0] dropped (pr: Field required)",
            id="upstream_without_pr",
        ),
        pytest.param(
            {"upstream": [UPSTREAM, {**UPSTREAM, "pr": "12"}]},
            "upstream[1] dropped (pr: Input should be a valid integer)",
            id="upstream_pr_string",
        ),
        pytest.param(
            {"galaxy_change": GALAXY_CHANGE[0]},
            "galaxy_change dropped (Input should be a valid list)",
            id="galaxy_change",
        ),
        pytest.param(
            {"galaxy_change": [{"repo": "galaxyproject/galaxy", "commit": "x"}, *GALAXY_CHANGE]},
            "galaxy_change[0] dropped (commit: String should match pattern '^[0-9a-f]{7,40}$')",
            id="galaxy_change_entry",
        ),
        pytest.param(
            {"reproducibility_reason": ["x"]},
            "reproducibility_reason dropped (Input should be a valid string)",
            id="reproducibility_reason",
        ),
        pytest.param(
            {"provenance": ["authored_against"]},
            "provenance dropped (Input should be a valid dictionary)",
            id="provenance",
        ),
        pytest.param(
            {"reviewed_by": "someone", "upstream": [{**UPSTREAM, "pr": "12", "note": "x"}]},
            "reviewed_by, upstream[0].note, upstream[0] dropped (pr: Input should be a valid integer)",
            id="with_unknown_keys",
        ),
    ],
)
def test_site_file_with_invalid_metadata_still_supplies_its_patch(
    tmp_path: Path, fields: dict[str, Any], names: str, caplog: pytest.LogCaptureFixture
) -> None:
    fixture = (GUARD_FIXTURES / "identifier_single_unsanitized" / "patches" / GUARD_REL).read_text()
    site_doc = {**yaml.safe_load(fixture), **fields}
    site = write_collection(tmp_path / "site", {GUARD_REL: site_doc}, name="site")
    public = write_collection(tmp_path / "public", {GUARD_REL: fixture}, name="public")
    tool = get_tool_source(functional_test_tool_path("identifier_single_unsanitized.xml"))

    with caplog.at_level(logging.INFO, logger="galaxy.tool_util.patches"):
        patched = load_db(site, public).apply_patches(tool)

    (state,) = patch_states(patched)
    assert (state.collection.name, state.state) == ("site", "applied")
    assert shadowed_of(state) == refs("public")
    assert "$clean_identifier" in command_text(patched.parse_command())
    assert ignored_warnings(caplog) == [("WARNING", ignored_line(f"patches/{GUARD_REL}", names, "site"))]
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR or "loads unpatched" in r.getMessage()]


def test_site_file_with_an_invalid_advisory_keeps_the_tool_from_loading(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    fixture = (GUARD_FIXTURES / "identifier_single_unsanitized" / "patches" / GUARD_REL).read_text()
    advisory = {k: v for k, v in ADVISORY.items() if k != "reason"}
    site = write_collection(
        tmp_path / "site", {GUARD_REL: {**yaml.safe_load(fixture), "advisory": advisory}}, name="site"
    )
    public = write_collection(tmp_path / "public", {GUARD_REL: fixture}, name="public")
    tool = get_tool_source(functional_test_tool_path("identifier_single_unsanitized.xml"))

    with caplog.at_level(logging.WARNING, logger="galaxy.tool_util.patches"):
        # the public collection's file would load, but the site's comes first
        assert refusal(load_db(site, public), tool) == refusal_line(GUARD_REL, "site", GUARD_REL[: -len(".yml")])

    (error,) = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert f"patches/{GUARD_REL} is invalid, skipped" in error and "advisory.reason" in error
    assert ignored_warnings(caplog) == []


def test_unknown_key_in_an_op_keeps_the_tool_from_loading(
    tmp_path: Path, probe: XmlToolSource, caplog: pytest.LogCaptureFixture
) -> None:
    doc = security_doc({**QUOTE_LABEL, "note": "x"}, reviewed_by="someone")
    first = write_collection(tmp_path / "first", {LOCAL_PROBE: doc}, name="first")
    second = write_collection(tmp_path / "second", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}, name="second")

    with caplog.at_level(logging.WARNING, logger="galaxy.tool_util.patches"):
        assert refusal(load_db(first, second), probe) == refusal_line(name="first")

    (error,) = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert f"patches/{LOCAL_PROBE} is invalid, skipped" in error and "note" in error
    assert ignored_warnings(caplog) == []


def test_codes_file_with_unknown_keys_loads_with_one_warning(
    tmp_path: Path, probe: XmlToolSource, caplog: pytest.LogCaptureFixture
) -> None:
    root = write_collection(
        tmp_path / "c", {LOCAL_PROBE: security_doc(QUOTE_LABEL, advisory={**ADVISORY, "code": "partial_fix"})}
    )
    entry = {**CODES["partial_fix"], "severity": 3}
    codes = {"format_version": 1, "aliases": {"old": "partial_fix"}, "codes": {"partial_fix": entry}}
    (root / "codes.yml").write_text(yaml.safe_dump(codes))

    with caplog.at_level(logging.WARNING, logger="galaxy.tool_util.patches"):
        db = load_db(root)
        patched = db.apply_patches(probe)

    assert len(db.collections) == 1
    (state,) = patch_states(patched)
    assert state.state == "applied" and state.advisory is not None
    assert (state.advisory.level, state.advisory.message) == ("must_fix", "Upgrade to 1.0+galaxy1 or later.")
    assert ignored_warnings(caplog) == [("WARNING", ignored_line("codes.yml", "aliases, codes.partial_fix.severity"))]


def test_collection_file_with_unknown_keys_loads_with_one_warning(
    tmp_path: Path, probe: XmlToolSource, caplog: pytest.LogCaptureFixture
) -> None:
    extra = {"digest": "0" * 64, "maintainers": ["someone"]}
    with caplog.at_level(logging.WARNING, logger="galaxy.tool_util.patches"):
        db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}, extra=extra))
        patched = db.apply_patches(probe)
    assert states_of(patched) == ["applied"]
    # the collection's own digest is a key Galaxy knows and doesn't read
    assert ignored_warnings(caplog) == [("WARNING", ignored_line("collection.yml", "maintainers"))]


@pytest.mark.parametrize(
    "advisory",
    [
        pytest.param({**ADVISORY, "code": "nope"}, id="unknown_code"),
        pytest.param({**ADVISORY, "code": "partial_fix", "action": "info"}, id="action_not_allowed_by_code"),
    ],
)
def test_advisory_code_checks_are_left_to_the_collection(
    tmp_path: Path, probe: XmlToolSource, advisory: dict[str, Any]
) -> None:
    doc = security_doc(**ADVISORY_ONLY, advisory=advisory)
    db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: doc}, codes=CODES))
    assert db.apply_patches(probe) is probe
    (state,) = patch_states(probe)
    assert state.state == "advisory" and state.advisory is not None
    assert (state.advisory.code, state.advisory.action) == (advisory["code"], advisory["action"])
    # a code codes.yml doesn't list has no level or message
    assert (state.advisory.level is None) == (advisory["code"] == "nope")


def fallback_state(tmp_path: Path, doc: dict[str, Any], codes: dict[str, Any] | None = None) -> PatchState:
    db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: doc}, codes=codes or CODES))
    (state,) = patch_states(db.apply_patches(write_tool(tmp_path / "tools" / "probe.xml")))
    assert state.state == "applied"
    return state


def test_unknown_advisory_action_shows_as_info(tmp_path: Path) -> None:
    state = fallback_state(tmp_path, security_doc(QUOTE_LABEL, advisory={**APPLIED_ADVISORY, "action": "escalate"}))
    assert state.advisory is not None and state.advisory.action == "info"


def test_unknown_vulnerable_shows_as_unknown(tmp_path: Path) -> None:
    state = fallback_state(tmp_path, security_doc(QUOTE_LABEL, advisory={**APPLIED_ADVISORY, "vulnerable": "partly"}))
    assert state.advisory is not None and state.advisory.vulnerable == "unknown"


def test_unknown_code_level_shows_as_must_fix(tmp_path: Path) -> None:
    codes = {"partial_fix": {**CODES["partial_fix"], "level": "critical"}}
    state = fallback_state(tmp_path, security_doc(QUOTE_LABEL, advisory=APPLIED_ADVISORY), codes)
    assert state.advisory is not None and state.advisory.level == "must_fix"


def test_unknown_code_actions_read_as_info(tmp_path: Path) -> None:
    codes = {"partial_fix": {**CODES["partial_fix"], "actions": ["escalate", "notify"]}}
    state = fallback_state(tmp_path, security_doc(QUOTE_LABEL, advisory=APPLIED_ADVISORY), codes)
    # the file's own action, which the code no longer lists, still loads and shows
    assert state.advisory is not None and state.advisory.action == "upgrade"
    entry = load_db(tmp_path / "c").collections[0].code("partial_fix")
    assert entry is not None and entry.actions == ["info"]


def test_unknown_merge_state_shows_as_mismatch(tmp_path: Path) -> None:
    state = fallback_state(tmp_path, security_doc(QUOTE_LABEL, upstream=[{**UPSTREAM, "merge_state": "partial"}]))
    assert [u.merge_state for u in state.upstream] == ["mismatch"]


def test_walk_refuses_hidden_and_bundled_keys(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    doc = security_doc(QUOTE_LABEL)
    files = {
        "Owner1/repo_a/patch_probe/1.0.yml": doc,
        "_local/CONVERTER_bed_to_gff/1.0.yml": doc,
        "_local/__x/1.0.yml": doc,
        "_local/.hidden/1.0.yml": doc,
        "_local/patch_probe/1.0+galaxy0.yaml": doc,
        LOCAL_PROBE: doc,
    }
    root = write_collection(tmp_path / "c", files)
    with caplog.at_level(logging.ERROR, logger="galaxy.tool_util.patches"):
        db = load_db(root)
    assert db.digest_for(("Owner1", "repo_a", "patch_probe", "1.0")) is not None
    assert db.digest_for(("_local", "CONVERTER_bed_to_gff", "1.0")) is None
    assert db.digest_for(("_local", "__x", "1.0")) is None
    assert db.digest_for(("_local", ".hidden", "1.0")) is None
    assert db.digest_for(LOCAL_KEY) is not None
    assert len([r for r in caplog.records if r.levelno >= logging.ERROR]) == 3


def test_walk_skips_lost_and_found_quietly(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    doc = security_doc(QUOTE_LABEL)
    kept = {LOCAL_PROBE: doc, f"{SHED_PROBE}.yml": doc, "_lost_and_foundx/repo_a/patch_probe/1.0.yml": doc}
    plain = write_collection(tmp_path / "plain", kept)
    lost = {
        "_lost_and_found/patch_probe/1.0+galaxy0.yml": doc,
        "_lost_and_found/owner1/repo_a/patch_probe/1.0+galaxy0.yml": doc,
        # A shed key's depth: walked as an owner, this would load as ("_lost_and_found", "repo_a", ...).
        "_lost_and_found/repo_a/patch_probe/1.0.yml": doc,
        "_lost_and_found/stray.yml": doc,
    }
    root = write_collection(tmp_path / "c", {**kept, **lost})
    with caplog.at_level(logging.WARNING, logger="galaxy.tool_util.patches"):
        db = load_db(root)
    assert not caplog.records
    assert db.digest_for(LOCAL_KEY) is not None
    assert db.digest_for(SHED_KEY) is not None
    assert db.digest_for(("_lost_and_foundx", "repo_a", "patch_probe", "1.0")) is not None
    assert db.digest_for(("_lost_and_found", "patch_probe", "1.0+galaxy0")) is None
    assert db.digest_for(("_lost_and_found", "repo_a", "patch_probe", "1.0")) is None
    (collection,) = db.collections
    assert not [p for p in collection.paths() if p.startswith("patches/_lost_and_found/")]
    summary = db.collections_summary().collections[0]
    assert summary.digest == load_db(plain).collections_summary().collections[0].digest


def test_walk_skips_exclusions_files(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    doc = security_doc(QUOTE_LABEL)
    kept = {LOCAL_PROBE: doc, f"{SHED_PROBE}.yml": doc}
    plain = patch_collection.PatchCollection(str(write_collection(tmp_path / "plain", kept)))
    # a collection keeps a version's exclusions beside its file; one without a version file beside it is skipped too
    exclusions = {
        "_local/patch_probe/1.0+galaxy0.exclusions.yml": {"excluded": ["x"]},
        f"{SHED_PROBE}.exclusions.yml": {"excluded": ["x"]},
        "_local/patch_probe/2.0.exclusions.yml": {"excluded": ["x"]},
    }
    root = write_collection(tmp_path / "c", {**kept, **exclusions})
    with caplog.at_level(logging.INFO, logger="galaxy.tool_util.patches"):
        collection = patch_collection.PatchCollection(str(root))
    assert not caplog.records
    assert collection.keys() == plain.keys() == {LOCAL_KEY, SHED_KEY}
    assert collection.version_file(("_local", "patch_probe", "1.0+galaxy0.exclusions")) is None
    assert collection.version_file(("_local", "patch_probe", "2.0.exclusions")) is None
    assert collection.paths() == plain.paths() == [f"patches/{LOCAL_PROBE}", f"patches/{SHED_PROBE}.yml"]
    assert collection.digest == plain.digest


def collection_error(*roots: Path) -> str:
    """Why the collections at ``roots`` don't load."""
    with pytest.raises(CollectionError) as e:
        load_db(*roots)
    return str(e.value)


def test_a_collection_that_cant_be_read_stops_the_others_from_loading(tmp_path: Path) -> None:
    good = write_collection(tmp_path / "good", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}, name="good")
    missing = tmp_path / "missing"
    line = f"tool patches: can't read collection {missing}: {missing} is not a directory."
    # wherever it is listed
    for roots in ((missing, good), (good, missing)):
        assert collection_error(*roots) == f"{line} Fix it or remove it from tool_patch_paths."


@pytest.mark.parametrize("patches,reason", [("link", "patches is a broken link"), ("file", "not a directory")])
def test_a_collection_whose_patches_are_out_of_reach_is_refused(tmp_path: Path, patches: str, reason: str) -> None:
    root = write_collection(tmp_path / "c", {LOCAL_PROBE: security_doc(QUOTE_LABEL)})
    (root / "patches").rename(tmp_path / "moved")
    if patches == "link":
        os.symlink("nowhere", root / "patches")
    else:
        (root / "patches").write_text("")
    assert reason in collection_error(root)


def test_a_collection_directory_without_read_permission_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = write_collection(tmp_path / "c", {LOCAL_PROBE: security_doc(QUOTE_LABEL)})
    scandir = os.scandir

    def denied(path: str) -> Any:
        if str(path).endswith("_local"):
            raise PermissionError(13, "Permission denied", path)
        return scandir(path)

    monkeypatch.setattr(os, "scandir", denied)
    error = collection_error(root)
    assert error.startswith(f"tool patches: can't read collection {root}: ") and "Permission denied" in error


# collection.yml's format_version is read before the rest of the file: another version, or none, is reported as the
# version it found
@pytest.mark.parametrize(
    "metadata,found",
    [
        pytest.param({"name": "bad", "format_version": 2}, "2", id="other_version"),
        pytest.param({"name": "bad", "format_version": "2"}, "'2'", id="other_version_text"),
        pytest.param({"name": "bad"}, "None", id="missing"),
        pytest.param(["name", "format_version"], "None", id="not_a_mapping"),
    ],
)
def test_an_unsupported_collection_format_version_is_named(tmp_path: Path, metadata: Any, found: str) -> None:
    bad = write_collection(tmp_path / "bad", {LOCAL_PROBE: security_doc(QUOTE_LABEL)})
    (bad / "collection.yml").write_text(yaml.safe_dump(metadata))
    assert f"collection {bad}: unsupported format_version {found} (this Galaxy reads 1)." in collection_error(bad)


# a null format_version is a null on a required key like name's, not a version this Galaxy doesn't read
@pytest.mark.parametrize(
    "nulls",
    [
        pytest.param({"version": NULL_MESSAGE}, id="version"),
        pytest.param({"name": NULL_REQUIRED_MESSAGE}, id="name"),
        pytest.param({"format_version": NULL_REQUIRED_MESSAGE}, id="format_version"),
        pytest.param({"name": NULL_REQUIRED_MESSAGE, "format_version": NULL_REQUIRED_MESSAGE}, id="name_and_format"),
    ],
)
def test_a_null_collection_key_is_named(tmp_path: Path, nulls: dict[str, str]) -> None:
    extra: dict[str, Any] = dict.fromkeys(nulls)
    bad = write_collection(tmp_path / "bad", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}, extra=extra)
    error = collection_error(bad)
    assert error.startswith(f"tool patches: can't read collection {bad}: invalid collection.yml: ")
    assert error.count("[type=") == len(nulls)
    for key, message in nulls.items():
        assert f"\n{key}\n  {message} [type=null_value" in error


@pytest.mark.parametrize("version,read", [(None, ""), ("2026.12.16", "2026.12.16"), (2026.12, "2026.12")])
def test_a_collection_version_is_read_as_text(tmp_path: Path, version: Any, read: str) -> None:
    extra = {} if version is None else {"version": version}
    root = write_collection(tmp_path / "c", {}, extra=extra)
    if version is None:
        metadata = yaml.safe_load((root / "collection.yml").read_text())
        del metadata["version"]
        (root / "collection.yml").write_text(yaml.safe_dump(metadata))
    assert patch_collection.PatchCollection(str(root)).version == read


@pytest.mark.parametrize("value", [True, 1.0, "1"])
def test_a_collection_format_version_of_another_type_is_refused(tmp_path: Path, value: Any) -> None:
    bad = write_collection(tmp_path / "bad", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}, extra={"format_version": value})
    assert "format_version" in collection_error(bad)


def test_a_collection_file_with_an_unhashable_key_is_refused(tmp_path: Path) -> None:
    bad = write_collection(tmp_path / "bad", {LOCAL_PROBE: security_doc(QUOTE_LABEL)})
    with open(bad / "collection.yml", "a") as f:
        f.write("? [a]\n: b\n")
    error = collection_error(bad)
    assert "can't read collection.yml" in error and "found unhashable key" in error


@pytest.mark.parametrize(
    "codes",
    [
        pytest.param({"partial_fix": {**CODES["partial_fix"], "level": 1}}, id="level_not_a_string"),
        pytest.param({"partial_fix": {**CODES["partial_fix"], "actions": "upgrade"}}, id="actions_not_a_list"),
        pytest.param({"partial_fix": {**CODES["partial_fix"], "message": 1}}, id="message_not_a_string"),
        pytest.param(
            {"partial_fix": {k: v for k, v in CODES["partial_fix"].items() if k != "message"}}, id="no_message"
        ),
    ],
)
def test_codes_file_with_a_wrongly_typed_entry_leaves_out_only_that_entry(
    tmp_path: Path, codes: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    other = {"level": "consider", "actions": ["info"], "message": "Look at {fixed_in}."}
    doc = security_doc(QUOTE_LABEL, advisory=APPLIED_ADVISORY)
    root = write_collection(tmp_path / "c", {LOCAL_PROBE: doc}, codes={**codes, "other_code": other})
    with caplog.at_level(logging.ERROR, logger="galaxy.tool_util.patches"):
        db = load_db(root)
        patched = db.apply_patches(write_tool(tmp_path / "tools" / "probe.xml"))

    (collection,) = db.collections
    assert collection.code("partial_fix") is None
    assert collection.code("other_code") is not None
    (state,) = patch_states(patched)
    assert state.state == "applied" and state.advisory is not None
    # the advisory's code is gone from the table, so it shows without a level or message
    assert (state.advisory.level, state.advisory.message) == (None, None)
    (error,) = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert error.startswith("tool patches: test-patches: codes.yml has invalid entries, left out: codes.partial_fix ")


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("format_version: [", id="yaml_syntax"),
        pytest.param(yaml.safe_dump(["partial_fix"]), id="not_a_mapping"),
        pytest.param(yaml.safe_dump({"format_version": 1}), id="no_codes"),
        pytest.param(yaml.safe_dump({"format_version": 1, "codes": ["partial_fix"]}), id="codes_not_a_mapping"),
        pytest.param(yaml.safe_dump({"format_version": 2, "codes": CODES}), id="format_version"),
        pytest.param(yaml.safe_dump({"format_version": "1", "codes": CODES}), id="format_version_string"),
        pytest.param(yaml.safe_dump({"format_version": True, "codes": CODES}), id="format_version_true"),
        pytest.param(yaml.safe_dump({"format_version": 1.0, "codes": CODES}), id="format_version_float"),
        pytest.param("format_version: 1\ncodes:\n  ? [partial_fix]\n  : {}\n", id="unhashable_key"),
        pytest.param(yaml.safe_dump({"format_version": 1, "codes": {**CODES, "other": None}}), id="null_code"),
        pytest.param(
            yaml.safe_dump(
                {"format_version": 1, "codes": {"partial_fix": {**CODES["partial_fix"], "actions": [None]}}}
            ),
            id="null_action",
        ),
        pytest.param(
            yaml.safe_dump({"format_version": 1, "codes": {"partial_fix": {**CODES["partial_fix"], "level": None}}}),
            id="null_level",
        ),
    ],
)
def test_unusable_codes_file_reads_as_absent(tmp_path: Path, content: str, caplog: pytest.LogCaptureFixture) -> None:
    root = write_collection(tmp_path / "c", {LOCAL_PROBE: security_doc(QUOTE_LABEL, advisory=APPLIED_ADVISORY)})
    (root / "codes.yml").write_text(content)
    with caplog.at_level(logging.ERROR, logger="galaxy.tool_util.patches"):
        db = load_db(root)
        patched = db.apply_patches(write_tool(tmp_path / "tools" / "probe.xml"))

    (collection,) = db.collections
    assert collection.code("partial_fix") is None
    # the file still counts towards the digests
    assert collection.codes_sha256 == sha256_text(content)
    (state,) = patch_states(patched)
    assert state.state == "applied" and state.advisory is not None
    assert (state.advisory.level, state.advisory.message) == (None, None)
    (error,) = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert error.startswith("tool patches: test-patches: codes.yml is unusable, read without it: ")


def test_builtin_collection_is_empty(tmp_path: Path) -> None:
    (summary,) = load_tool_patch_database(["builtin"]).collections_summary().collections
    (empty,) = load_db(write_collection(tmp_path / "empty", {})).collections_summary().collections
    assert summary.name == "galaxy-builtin"
    assert summary.digest == empty.digest


@pytest.mark.parametrize(
    "dirstate,requires", [(DIRSTATE_V1, "store\n"), (DIRSTATE_V2, "dirstate-v2\nstore\n")], ids=["v1", "v2"]
)
@pytest.mark.parametrize("changeset", [NODE_HEX[:12], NODE_HEX], ids=["short", "full"])
def test_override_for_checked_out_changeset(tmp_path: Path, dirstate: bytes, requires: str, changeset: str) -> None:
    tool = shed_repo_tool(tmp_path, dirstate, requires)
    override = f"{SHED_PROBE}/@{changeset}.yml"
    root = write_collection(
        tmp_path / "c", {f"{SHED_PROBE}.yml": security_doc(QUOTE_LABEL), override: security_doc(OVERRIDE_OP)}
    )
    db = load_db(root)

    patched = db.apply_patches(tool, guid=SHED_GUID)

    (state,) = patch_states(patched)
    assert state.path == f"patches/{override}"
    command = patched.parse_command()
    assert command is not None and "cat -- '$input1'" in command and "echo $label >>" in command
    assert patched.patch_state is not None
    assert patched.patch_state.digest == db.digest_for(SHED_KEY, NODE_HEX)
    assert db.digest_for(SHED_KEY, NODE_HEX) != db.digest_for(SHED_KEY)


def test_tool_digest_matches_applied_digest(tmp_path: Path) -> None:
    tool = shed_repo_tool(tmp_path)
    root = write_collection(
        tmp_path / "c", {f"{SHED_PROBE}.yml": security_doc(QUOTE_LABEL), OVERRIDE_REL: security_doc(OVERRIDE_OP)}
    )
    db = load_db(root)
    patched = db.apply_patches(tool, guid=SHED_GUID)
    assert patched.patch_state is not None
    assert db.tool_digest(SHED_KEY, str(tool.source_path)) == patched.patch_state.digest
    assert db.tool_digest(SHED_KEY, str(tmp_path / "elsewhere")) == db.digest_for(SHED_KEY)


def test_changeset_follows_dirstate_rewrites(tmp_path: Path) -> None:
    tool = shed_repo_tool(tmp_path)
    root = write_collection(
        tmp_path / "c", {f"{SHED_PROBE}.yml": security_doc(QUOTE_LABEL), OVERRIDE_REL: security_doc(OVERRIDE_OP)}
    )
    db = load_db(root)
    (state,) = patch_states(db.apply_patches(tool, guid=SHED_GUID))
    assert state.path == f"patches/{OVERRIDE_REL}"

    # an in-place repository update checks out another changeset
    dirstate = tmp_path / "repo" / ".hg" / "dirstate"
    dirstate.write_bytes(bytes(range(100, 120)) + b"\0" * 20)
    stat = dirstate.stat()
    os.utime(dirstate, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    updated = get_tool_source(config_file=str(tool.source_path))

    (state,) = patch_states(db.apply_patches(updated, guid=SHED_GUID))
    assert state.path == f"patches/{SHED_PROBE}.yml"


@pytest.mark.parametrize(
    "guid,tool_id,version,key",
    [
        (SHED_GUID, "ignored", "ignored", SHED_KEY),
        (None, "patch_probe", "1.0+galaxy0", LOCAL_KEY),
        ("patch_probe", "patch_probe", "1.0+galaxy0", LOCAL_KEY),
        (None, "patch_probe", None, None),
    ],
)
def test_key_from_ids(guid: str | None, tool_id: str | None, version: str | None, key: tuple[str, ...] | None) -> None:
    assert key_from_ids(guid, tool_id, version) == key


@pytest.mark.parametrize("case", ["other_changeset", "override_mismatch", "unreadable_dirstate", "no_repository"])
def test_version_file_without_a_usable_override(tmp_path: Path, case: str) -> None:
    if case == "no_repository":
        tool = write_tool(tmp_path / "plain" / "probe.xml")
    else:
        tool = shed_repo_tool(tmp_path, b"" if case == "unreadable_dirstate" else DIRSTATE_V1)
    override_name = "ffffffffffff" if case == "other_changeset" else NODE_HEX[:12]
    override_op = text_op("absent anchor", "x") if case == "override_mismatch" else OVERRIDE_OP
    root = write_collection(
        tmp_path / "c",
        {
            f"{SHED_PROBE}.yml": security_doc(QUOTE_LABEL),
            f"{SHED_PROBE}/@{override_name}.yml": security_doc(override_op),
        },
    )

    patched = load_db(root).apply_patches(tool, guid=SHED_GUID)

    (state,) = patch_states(patched)
    assert (state.state, state.path) == ("applied", f"patches/{SHED_PROBE}.yml")
    assert "echo '$label' >>" in command_text(patched.parse_command())


@pytest.mark.parametrize("matches", [True, False])
def test_advisory_override_checks_expanded_sha256(tmp_path: Path, matches: bool) -> None:
    tool = shed_repo_tool(tmp_path)
    sha = sha256_text(tool.to_string()) if matches else "0" * 64
    override = security_doc(**ADVISORY_ONLY, advisory={**ADVISORY, "expanded_sha256": sha})
    root = write_collection(tmp_path / "c", {f"{SHED_PROBE}.yml": security_doc(QUOTE_LABEL), OVERRIDE_REL: override})
    result = load_db(root).apply_patches(tool, guid=SHED_GUID)
    assert states_of(result) == (["advisory"] if matches else ["applied"])


def test_symlinked_override(tmp_path: Path) -> None:
    tool = shed_repo_tool(tmp_path)
    target = f"{SHED_PROBE}/@abcdefabcdef.yml"
    root = write_collection(
        tmp_path / "c", {f"{SHED_PROBE}.yml": security_doc(QUOTE_LABEL), target: security_doc(OVERRIDE_OP)}
    )
    os.symlink("@abcdefabcdef.yml", root / "patches" / OVERRIDE_REL)

    patched = load_db(root).apply_patches(tool, guid=SHED_GUID)

    (state,) = patch_states(patched)
    assert state.path == f"patches/{OVERRIDE_REL}"
    assert state.digest == hashlib.sha256((root / "patches" / target).read_bytes()).hexdigest()
    assert "cat -- '$input1'" in command_text(patched.parse_command())


def test_symlink_outside_the_collection_is_refused(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    tool = shed_repo_tool(tmp_path)
    root = write_collection(tmp_path / "c", {f"{SHED_PROBE}.yml": security_doc(QUOTE_LABEL)})
    outside = tmp_path / "outside.yml"
    outside.write_text(yaml.safe_dump(security_doc(OVERRIDE_OP)))
    link = root / "patches" / OVERRIDE_REL
    link.parent.mkdir()
    os.symlink(outside, link)
    with caplog.at_level(logging.ERROR, logger="galaxy.tool_util.patches"):
        db = load_db(root)
    assert any("outside" in r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR)
    # the override is never read, and the version file isn't used in its place
    assert refusal(db, tool, guid=SHED_GUID) == refusal_line(OVERRIDE_REL, key=SHED_PROBE)


@pytest.mark.parametrize("target", ["missing.yml", "../../../../outside.yml", "."])
def test_a_version_file_that_is_no_file_in_the_collection_keeps_the_tool_from_loading(
    tmp_path: Path, probe: XmlToolSource, target: str
) -> None:
    root = write_collection(tmp_path / "c", {"_local/other/1.0.yml": security_doc(QUOTE_LABEL)})
    (tmp_path / "outside.yml").write_text(yaml.safe_dump(security_doc(QUOTE_LABEL)))
    link = root / "patches" / LOCAL_PROBE
    link.parent.mkdir(parents=True)
    os.symlink(target, link)
    db = load_db(root)
    assert refusal(db, probe) == refusal_line()
    # it has no content to hash, but the digests still work
    assert db.token() and db.tool_digest(LOCAL_KEY)


def test_concurrent_apply_parses_each_file_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}))
    parses = []
    original = patch_collection.parse_patch_yaml

    def counting(data: bytes) -> Any:
        parses.append(1)
        return original(data)

    monkeypatch.setattr(patch_collection, "parse_patch_yaml", counting)
    sources = [write_tool(tmp_path / f"t{i}" / "probe.xml") for i in range(16)]
    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(db.apply_patches, sources))
    assert all(states_of(r) == ["applied"] for r in results)
    assert len(parses) == 1


@pytest.mark.skipif(shutil.which("hg") is None, reason="Mercurial is not installed")
@pytest.mark.parametrize("v2", [False, True])
def test_dirstate_of_real_repository(tmp_path: Path, v2: bool) -> None:
    repo = tmp_path / "repo"
    # pure-Python Mercurial needs the slow path allowed for dirstate-v2
    config = ["--config", "storage.dirstate-v2.slow-path=allow"]
    flag = f"format.use-dirstate-v2={'yes' if v2 else 'no'}"
    subprocess.run(["hg", *config, "--config", flag, "init", str(repo)], check=True)
    (repo / "a.txt").write_text("a")
    hg = ["hg", "--cwd", str(repo), *config, "--config", "ui.username=test"]
    subprocess.run([*hg, "commit", "-A", "-m", "a"], check=True, capture_output=True)
    node = subprocess.run([*hg, "log", "-r", ".", "-T", "{node}"], check=True, capture_output=True, text=True).stdout
    assert ("dirstate-v2" in (repo / ".hg" / "requires").read_text()) == v2
    assert read_working_parent(str(repo)) == node


def test_override_keeps_its_security_fix_when_its_compat_unit_mismatches(tmp_path: Path) -> None:
    tool = shed_repo_tool(tmp_path)
    override = security_doc(
        {**OVERRIDE_OP, "kind": "security"},
        {**text_op("absent anchor", "x"), "kind": "compat"},
        kind="mixed",
        needed_from="26.1",
        galaxy_change=GALAXY_CHANGE,
        upstream=[{**UPSTREAM, "kind": "security"}],
    )
    root = write_collection(
        tmp_path / "c", {f"{SHED_PROBE}.yml": security_doc(text_op("absent anchor", "y")), OVERRIDE_REL: override}
    )

    patched = load_db(root).apply_patches(tool, guid=SHED_GUID)

    assert {(s.kind, s.state, s.path) for s in patch_states(patched)} == {
        ("security", "applied", f"patches/{OVERRIDE_REL}"),
        ("compat", "mismatch", f"patches/{OVERRIDE_REL}"),
    }
    assert "cat -- '$input1'" in command_text(patched.parse_command())


def test_override_without_security_ops_survives_a_python2to3_mismatch(tmp_path: Path) -> None:
    tool = shed_repo_tool(tmp_path)
    override = compat_doc(
        {**OVERRIDE_OP, "kind": "compat"},
        {**text_op("#if $b <> 1", "#if $b != 1"), "kind": "python2to3"},
        kind="mixed",
    )
    root = write_collection(
        tmp_path / "c", {f"{SHED_PROBE}.yml": compat_doc(text_op("absent anchor", "y")), OVERRIDE_REL: override}
    )

    patched = load_db(root).apply_patches(tool, guid=SHED_GUID)

    assert {(s.kind, s.state, s.path) for s in patch_states(patched)} == {
        ("python2to3", "mismatch", f"patches/{OVERRIDE_REL}"),
        ("compat", "applied", f"patches/{OVERRIDE_REL}"),
    }
    assert "cat -- '$input1'" in command_text(patched.parse_command())


def test_digests_follow_codes_and_ignore_coverage(tmp_path: Path) -> None:
    root = write_collection(tmp_path / "c", {LOCAL_PROBE: security_doc(QUOTE_LABEL)})
    db = load_db(root)
    plain = (db.digest_for(LOCAL_KEY), db.collections_summary().collections[0].digest, db.token())
    # coverage/ is collection-internal provenance; Galaxy doesn't read it.
    coverage = root / "coverage" / "_local" / "patch_probe" / "1.0+galaxy0.json"
    coverage.parent.mkdir(parents=True)
    coverage.write_text('{"checked": [{"expanded_sha256": "%s"}]}' % ("0" * 64))
    db = load_db(root)
    assert (db.digest_for(LOCAL_KEY), db.collections_summary().collections[0].digest, db.token()) == plain
    write_collection(root, {}, codes=CODES)
    db = load_db(root)
    coded = (db.digest_for(LOCAL_KEY), db.collections_summary().collections[0].digest, db.token())
    assert all(p != c for p, c in zip(plain, coded))


@pytest.mark.parametrize("position", ["first", "before:b"])
def test_add_element_keeps_mixed_text_once(tmp_path: Path, position: str) -> None:
    tool = write_tool(
        tmp_path / "probe.xml", PROBE_TOOL.replace("<help>Old help.</help>", "<help>Real text <b>x</b></help>")
    )
    op = {"add_element": {"parent": "help", "new": "<i/>", "position": position, "occurrences": 1}}
    result = run(tool, op)
    assert result.tree is not None
    help_el = result.tree.getroot().find("help")
    assert help_el is not None
    assert etree.tostring(help_el, method="text", encoding="unicode").count("Real text") == 1


def test_summary_counts_applied_states(tmp_path: Path, probe: XmlToolSource) -> None:
    db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}))
    db.apply_patches(probe)
    db.apply_patches(db.apply_patches(write_tool(tmp_path / "again" / "probe.xml")))
    tally = "applied 2, already_applied 1, mismatch 0, skipped 0, advisory 0, exposed 0, shadowed 0"
    assert db.summary().endswith(f"; {tally}")
    since = db.state_counts()
    db.apply_patches(write_tool(tmp_path / "third" / "probe.xml"))
    tally = "applied 1, already_applied 0, mismatch 0, skipped 0, advisory 0, exposed 0, shadowed 0"
    assert db.summary(since=since).endswith(f"; {tally}")
    assert db.summary().startswith("tool patches: test-patches 2026.11.25 digest ")


def test_engine_version_is_in_the_digests(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}))
    before = (db.digest_for(LOCAL_KEY), db.token())
    monkeypatch.setattr("galaxy.tool_util.patches.database.ENGINE_VERSION", 2)
    after = (db.digest_for(LOCAL_KEY), db.token())
    assert all(b != a for b, a in zip(before, after))


def test_duplicate_yaml_keys_reject_the_file(tmp_path: Path, probe: XmlToolSource) -> None:
    doc = yaml.safe_dump(security_doc(QUOTE_LABEL)) + "reproducibility_doc: A second doc.\n"
    db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: doc}))
    assert refusal(db, probe) == refusal_line()


@pytest.mark.parametrize(
    "key",
    [
        pytest.param("[a]", id="sequence"),
        pytest.param("{a: b}", id="mapping"),
        pytest.param("!!set {a}", id="set"),
    ],
)
def test_unhashable_yaml_keys_reject_the_file(
    tmp_path: Path, probe: XmlToolSource, key: str, caplog: pytest.LogCaptureFixture
) -> None:
    doc = yaml.safe_dump(security_doc(QUOTE_LABEL)) + f"metadata:\n  ? {key}\n  : b\n"
    with caplog.at_level(logging.ERROR, logger="galaxy.tool_util.patches"):
        db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: doc}))
        assert refusal(db, probe) == refusal_line()
    (error,) = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert error.startswith(f"tool patches: test-patches: patches/{LOCAL_PROBE} is invalid, skipped: ")
    assert "found unhashable key" in error


# --- script_sha256 guards and the advisories of applied units ---

PROBE_SCRIPT = "print('installed')\n"
SCRIPT_GUARD = {"path": "scripts/probe.py", "sha256": sha256_text(PROBE_SCRIPT)}
APPLIED_ADVISORY = {**ADVISORY, "code": "partial_fix"}


GUARD_FIXTURES = Path(galaxy_directory()) / "test" / "functional" / "tool_patches"
GUARD_REL = "_local/identifier_single_unsanitized/1.0.0.yml"
LOCAL_PROBE_REL = f"patches/{LOCAL_PROBE}"
FIXED_SCRIPT = "print('fixed')\n"
FIXED_SHA256 = sha256_text(FIXED_SCRIPT)
BAD_SCRIPT_PATH = "script_sha256 path must be a normalised path relative to the tool directory"


def guarded_probe(tmp_path: Path, script: str | None = PROBE_SCRIPT) -> XmlToolSource:
    """The probe tool, with scripts/probe.py next to it unless script is None."""
    if script is not None:
        (tmp_path / "tools" / "scripts").mkdir(parents=True, exist_ok=True)
        (tmp_path / "tools" / "scripts" / "probe.py").write_text(script)
    return write_tool(tmp_path / "tools" / "probe.xml")


def guarded_db(tmp_path: Path, *ops: dict[str, Any], **fields: Any) -> ToolPatchDatabase:
    doc = security_doc(*(ops or (QUOTE_LABEL,)), **{"script_sha256": SCRIPT_GUARD, **fields})
    return load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: doc}, codes=CODES))


@pytest.mark.parametrize("path", ["s.py", "scripts/probe.py", "a.b/c-d_e.py", "...py", "x/..y"])
def test_script_sha256_accepts_normalised_relative_paths(path: str) -> None:
    patch = PatchFile.model_validate(security_doc(QUOTE_LABEL, script_sha256={**SCRIPT_GUARD, "path": path}))
    assert patch.script_sha256 is not None and patch.script_sha256.path == path


@pytest.mark.parametrize(
    "guard,match",
    [
        pytest.param({**SCRIPT_GUARD, "path": ""}, BAD_SCRIPT_PATH, id="empty"),
        pytest.param({**SCRIPT_GUARD, "path": "."}, BAD_SCRIPT_PATH, id="dot"),
        pytest.param({**SCRIPT_GUARD, "path": ".."}, BAD_SCRIPT_PATH, id="dotdot"),
        pytest.param({**SCRIPT_GUARD, "path": "../s.py"}, BAD_SCRIPT_PATH, id="parent"),
        pytest.param({**SCRIPT_GUARD, "path": "a/../../s.py"}, BAD_SCRIPT_PATH, id="parent_inside"),
        pytest.param({**SCRIPT_GUARD, "path": "a/../s.py"}, BAD_SCRIPT_PATH, id="not_normalised"),
        pytest.param({**SCRIPT_GUARD, "path": "./s.py"}, BAD_SCRIPT_PATH, id="leading_dot"),
        pytest.param({**SCRIPT_GUARD, "path": "a//s.py"}, BAD_SCRIPT_PATH, id="double_slash"),
        pytest.param({**SCRIPT_GUARD, "path": "a/"}, BAD_SCRIPT_PATH, id="trailing_slash"),
        pytest.param({**SCRIPT_GUARD, "path": "/opt/tools/s.py"}, BAD_SCRIPT_PATH, id="absolute"),
        pytest.param({**SCRIPT_GUARD, "path": "//s.py"}, BAD_SCRIPT_PATH, id="double_slash_absolute"),
        pytest.param({**SCRIPT_GUARD, "path": "..\\s.py"}, BAD_SCRIPT_PATH, id="backslash_parent"),
        pytest.param({**SCRIPT_GUARD, "path": "a\\s.py"}, BAD_SCRIPT_PATH, id="backslash"),
        pytest.param({**SCRIPT_GUARD, "path": "s\0.py"}, BAD_SCRIPT_PATH, id="nul"),
        pytest.param({**SCRIPT_GUARD, "path": 1}, "string", id="path_not_a_string"),
        pytest.param({**SCRIPT_GUARD, "sha256": SCRIPT_GUARD["sha256"].upper()}, "pattern", id="uppercase_sha256"),
        pytest.param({**SCRIPT_GUARD, "sha256": SCRIPT_GUARD["sha256"][:-1]}, "pattern", id="short_sha256"),
        pytest.param({**SCRIPT_GUARD, "sha256": SCRIPT_GUARD["sha256"] + "0"}, "pattern", id="long_sha256"),
        pytest.param({**SCRIPT_GUARD, "sha256": "g" * 64}, "pattern", id="not_hex"),
        pytest.param({"path": "s.py"}, "sha256", id="no_sha256"),
        pytest.param({"sha256": SCRIPT_GUARD["sha256"]}, "path", id="no_path"),
        pytest.param({**SCRIPT_GUARD, "size": 1}, "size", id="extra_key"),
        pytest.param("s.py", "ScriptGuard", id="not_a_mapping"),
    ],
)
def test_invalid_script_sha256_is_rejected(guard: Any, match: str) -> None:
    with pytest.raises(ValidationError, match=match):
        PatchFile.model_validate(security_doc(QUOTE_LABEL, script_sha256=guard))


def test_advisory_only_file_cannot_carry_script_sha256() -> None:
    doc = security_doc(**ADVISORY_ONLY, advisory=APPLIED_ADVISORY, script_sha256=SCRIPT_GUARD)
    with pytest.raises(ValidationError, match="advisory-only file can't carry \\['script_sha256'\\]"):
        PatchFile.model_validate(doc)


def test_script_sha256_match_applies(tmp_path: Path) -> None:
    tool = guarded_probe(tmp_path)
    db = guarded_db(tmp_path)
    patched = db.apply_patches(tool)
    assert "echo '$label' >>" in command_text(patched.parse_command())
    (state,) = patch_states(patched)
    assert (state.state, state.detail, state.advisory) == ("applied", None, None)
    assert patched.patch_state is not None
    assert patched.patch_state.digest == db.tool_digest(LOCAL_KEY, str(tmp_path / "tools" / "probe.xml"))


def guard_detail(tmp_path: Path, tool: XmlToolSource, **fields: Any) -> str:
    """The detail of the one mismatched unit; the tool is left unpatched."""
    db = guarded_db(tmp_path, **fields)
    assert db.apply_patches(tool) is tool
    (state,) = patch_states(tool)
    assert state.state == "mismatch" and state.detail is not None and state.advisory is not None
    assert (state.advisory.code, state.advisory.vulnerable) == ("revision_mismatch", "unknown")
    return str(state.detail)


def test_script_sha256_differing_script_is_a_mismatch(tmp_path: Path) -> None:
    detail = guard_detail(tmp_path, guarded_probe(tmp_path, FIXED_SCRIPT))
    assert (
        detail == f"the installed script scripts/probe.py differs from the one in script_sha256 (sha256 {FIXED_SHA256})"
    )


def test_script_sha256_missing_script_is_a_mismatch(tmp_path: Path) -> None:
    detail = guard_detail(tmp_path, guarded_probe(tmp_path, script=None))
    assert detail == "the installed script scripts/probe.py is missing"


@pytest.mark.parametrize("target", ["outside_file", "outside_directory"])
def test_script_sha256_symlink_out_of_the_tool_directory_is_a_mismatch(tmp_path: Path, target: str) -> None:
    tool = guarded_probe(tmp_path, script=None)
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "probe.py").write_text(PROBE_SCRIPT)
    if target == "outside_file":
        (tmp_path / "tools" / "scripts").mkdir()
        (tmp_path / "tools" / "scripts" / "probe.py").symlink_to(outside / "probe.py")
    else:
        (tmp_path / "tools" / "scripts").symlink_to(outside)
    assert guard_detail(tmp_path, tool) == "the installed script scripts/probe.py resolves outside the tool directory"


def test_script_sha256_symlink_inside_the_tool_directory_applies(tmp_path: Path) -> None:
    tool = guarded_probe(tmp_path, script=None)
    (tmp_path / "tools" / "real.py").write_text(PROBE_SCRIPT)
    (tmp_path / "tools" / "scripts").mkdir()
    (tmp_path / "tools" / "scripts" / "probe.py").symlink_to("../real.py")
    assert states_of(guarded_db(tmp_path).apply_patches(tool)) == ["applied"]


def test_script_sha256_directory_is_a_mismatch(tmp_path: Path) -> None:
    tool = guarded_probe(tmp_path, script=None)
    (tmp_path / "tools" / "scripts" / "probe.py").mkdir(parents=True)
    assert guard_detail(tmp_path, tool) == "the installed script scripts/probe.py is not a regular file"


def test_script_sha256_fifo_is_a_mismatch_without_blocking(tmp_path: Path) -> None:
    tool = guarded_probe(tmp_path, script=None)
    (tmp_path / "tools" / "scripts").mkdir()
    os.mkfifo(tmp_path / "tools" / "scripts" / "probe.py")
    assert guard_detail(tmp_path, tool) == "the installed script scripts/probe.py is not a regular file"


def test_script_sha256_without_a_tool_directory_is_a_mismatch(tmp_path: Path) -> None:
    tool = get_tool_source(xml_tree=guarded_probe(tmp_path).xml_tree)
    assert isinstance(tool, XmlToolSource) and tool.source_path is None
    detail = guard_detail(tmp_path, tool)
    assert (
        detail
        == "no tool directory is known, so the installed script scripts/probe.py can't be checked against script_sha256"
    )


@pytest.mark.parametrize("series,compat", [("26.1", "mismatch"), ("26.0", "skipped")])
def test_script_sha256_mismatch_covers_every_unit_and_keeps_the_advisory(
    tmp_path: Path, series: str, compat: str
) -> None:
    tool = guarded_probe(tmp_path, FIXED_SCRIPT)
    doc = security_doc(
        {**QUOTE_LABEL, "kind": "security"},
        {**text_op("cat '$input1' >", "cat -- '$input1' >"), "kind": "compat"},
        kind="mixed",
        upstream=[{**UPSTREAM, "kind": "security"}],
        galaxy_change=GALAXY_CHANGE,
        needed_from="26.1",
        script_sha256=SCRIPT_GUARD,
        advisory={**APPLIED_ADVISORY, "kind": "security"},
    )
    db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: doc}, codes=CODES), galaxy_series=series)
    assert db.apply_patches(tool) is tool
    states = [(s.kind, s.state, s.advisory.code if s.advisory else None) for s in patch_states(tool)]
    assert states == [
        ("security", "mismatch", "revision_mismatch"),
        ("security", "advisory", "partial_fix"),
        ("compat", compat, "revision_mismatch" if compat == "mismatch" else None),
    ]
    assert {s.detail for s in patch_states(tool) if s.state == "mismatch"} == {
        f"the installed script scripts/probe.py differs from the one in script_sha256 (sha256 {FIXED_SHA256})"
    }


def test_script_sha256_python2to3_mismatch_raises_no_advisory(tmp_path: Path) -> None:
    tool = write_tool(tmp_path / "tools" / "probe.xml", PY2_TOOL)
    db = load_db(
        write_collection(tmp_path / "c", {LOCAL_PROBE: python2to3_doc(NE_OP, script_sha256=SCRIPT_GUARD)}, codes=CODES)
    )
    assert db.apply_patches(tool) is tool
    (state,) = patch_states(tool)
    assert (state.kind, state.state, state.advisory) == ("python2to3", "mismatch", None)
    assert state.detail == "the installed script scripts/probe.py is missing"


def test_script_sha256_outcome_is_in_the_digest(tmp_path: Path) -> None:
    tool_path = str(tmp_path / "tools" / "probe.xml")
    guarded_probe(tmp_path)
    db = guarded_db(tmp_path)
    script = tmp_path / "tools" / "scripts" / "probe.py"
    matching = db.tool_digest(LOCAL_KEY, tool_path)
    script.write_text(FIXED_SCRIPT)
    differing = db.tool_digest(LOCAL_KEY, tool_path)
    script.unlink()
    missing = db.tool_digest(LOCAL_KEY, tool_path)
    assert len({matching, differing, missing, db.tool_digest(LOCAL_KEY)}) == 4
    script.write_text(PROBE_SCRIPT)
    assert db.tool_digest(LOCAL_KEY, tool_path) == matching
    # A file without a guard does not depend on the tool directory.
    plain = load_db(write_collection(tmp_path / "plain", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}))
    assert plain.tool_digest(LOCAL_KEY, tool_path) == plain.tool_digest(LOCAL_KEY) == plain.digest_for(LOCAL_KEY)


def test_script_sha256_is_checked_once_per_apply(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tool = guarded_probe(tmp_path)
    db = guarded_db(tmp_path)
    checked: list[str] = []
    original = patch_database.check_script_guard

    def counting(guard: ScriptGuard, tool_dir: str | None) -> patch_database.ScriptGuardResult:
        checked.append(guard.path)
        return original(guard, tool_dir)

    monkeypatch.setattr(patch_database, "check_script_guard", counting)
    patched = db.apply_patches(tool)
    # The states and the digest recorded with them come from one read of the script.
    assert checked == ["scripts/probe.py"]
    assert patched.patch_state is not None
    assert patched.patch_state.digest == db.tool_digest(LOCAL_KEY, str(tmp_path / "tools" / "probe.xml"))


def test_script_sha256_digest_parses_only_files_naming_the_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}))
    parsed: list[str] = []
    original = patch_collection.PatchCollection._parse

    def recording(self: patch_collection.PatchCollection, rel: str) -> patch_collection.LoadedPatch | None:
        parsed.append(rel)
        return original(self, rel)

    monkeypatch.setattr(patch_collection.PatchCollection, "_parse", recording)
    assert db.tool_digest(LOCAL_KEY, str(tmp_path / "tools" / "probe.xml")) is not None
    assert parsed == []


def test_script_sha256_written_other_than_as_a_plain_key_is_refused(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # YAML reads the escaped key as script_sha256, but the digest finds guards by the plain bytes.
    content = yaml.safe_dump(security_doc(QUOTE_LABEL, script_sha256=SCRIPT_GUARD)).replace(
        "script_sha256:", '"script\\x5fsha256":'
    )
    assert b"script_sha256" not in content.encode()
    tool = guarded_probe(tmp_path)
    db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: content}))
    with caplog.at_level(logging.ERROR, logger="galaxy.tool_util.patches"):
        assert refusal(db, tool) == refusal_line()
    assert any("script_sha256 must be written as a plain key" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("first", ["load", "digest"])
def test_script_sha256_is_in_the_digest_whichever_comes_first(tmp_path: Path, first: str) -> None:
    tool_path = str(guarded_probe(tmp_path).source_path)
    db = guarded_db(tmp_path)
    (collection,) = db.collections
    if first == "load":
        assert collection.load(LOCAL_PROBE_REL) is not None
    matching = db.tool_digest(LOCAL_KEY, tool_path)
    (tmp_path / "tools" / "scripts" / "probe.py").write_text(FIXED_SCRIPT)
    assert db.tool_digest(LOCAL_KEY, tool_path) != matching
    assert collection.script_guard(LOCAL_PROBE_REL) is not None


def test_script_sha256_failing_override_falls_back_to_the_version_file(tmp_path: Path) -> None:
    tool = shed_repo_tool(tmp_path)
    root = write_collection(
        tmp_path / "c",
        {
            f"{SHED_PROBE}.yml": security_doc(QUOTE_LABEL),
            OVERRIDE_REL: security_doc(OVERRIDE_OP, script_sha256=SCRIPT_GUARD),
        },
    )
    db = load_db(root)
    patched = db.apply_patches(tool, guid=SHED_GUID)
    (state,) = patch_states(patched)
    assert (state.state, state.path) == ("applied", f"patches/{SHED_PROBE}.yml")
    assert "echo '$label' >>" in command_text(patched.parse_command())
    assert patched.patch_state is not None
    assert patched.patch_state.digest == db.tool_digest(SHED_KEY, str(tool.source_path))


def test_script_sha256_fixture_pins_the_tool_file() -> None:
    """The fixture guards name the tool file itself; an edit to that file needs the fixture's sha256 updated."""
    guarded = PatchFile.model_validate(
        yaml.safe_load(
            (GUARD_FIXTURES / "identifier_single_unsanitized_script_guard" / "patches" / GUARD_REL).read_text()
        )
    )
    tool_file = Path(galaxy_directory()) / "test" / "functional" / "tools" / "identifier_single_unsanitized.xml"
    assert guarded.script_sha256 is not None
    assert guarded.script_sha256.sha256 == hashlib.sha256(tool_file.read_bytes()).hexdigest()


@pytest.mark.parametrize(
    "collection,tool_dir,states",
    [
        ("identifier_single_unsanitized_script_guard", "functional", [("applied", None)]),
        ("identifier_single_unsanitized_script_guard", "copy_with_other_content", [("mismatch", "revision_mismatch")]),
        (
            "identifier_single_unsanitized_script_guard_mismatch",
            "functional",
            [("mismatch", "revision_mismatch"), ("advisory", "partial_fix")],
        ),
    ],
)
def test_script_sha256_fixture_collections(
    tmp_path: Path, collection: str, tool_dir: str, states: list[tuple[str, str | None]]
) -> None:
    tool_path = functional_test_tool_path("identifier_single_unsanitized.xml")
    if tool_dir == "copy_with_other_content":
        copy = tmp_path / "identifier_single_unsanitized.xml"
        copy.write_text(Path(tool_path).read_text() + "<!-- installed from another revision -->\n")
        tool_path = str(copy)
    tool = get_tool_source(tool_path)
    db = load_db(GUARD_FIXTURES / collection)
    patched = db.apply_patches(tool)
    assert [(s.state, s.advisory.code if s.advisory else None) for s in patch_states(patched)] == states
    assert ("#set $clean_identifier" in patched.to_string()) is (states[0][0] == "applied")
    assert patched.patch_state is not None and patched.patch_state.digest == db.tool_digest(
        ("_local", "identifier_single_unsanitized", "1.0.0"), tool_path
    )


def test_applied_unit_keeps_its_advisory(
    tmp_path: Path, probe: XmlToolSource, caplog: pytest.LogCaptureFixture
) -> None:
    doc = security_doc(QUOTE_LABEL, advisory=APPLIED_ADVISORY)
    db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: doc}, codes=CODES))
    with caplog.at_level(logging.DEBUG, logger="galaxy.tool_util.patches"):
        patched = db.apply_patches(probe)
    (state,) = patch_states(patched)
    assert state.state == "applied" and state.advisory is not None
    assert (state.advisory.code, state.advisory.level, state.advisory.vulnerable) == ("partial_fix", "must_fix", True)
    (dumped,) = patches_as_dicts(patched.patch_state) or []
    assert dumped["state"] == "applied" and dumped["advisory"]["code"] == "partial_fix"
    logged = [(r.levelname, r.getMessage()) for r in caplog.records if "patch_probe" in r.getMessage()]
    where = f"test-patches:patches/{LOCAL_PROBE}"
    assert logged == [
        (
            "WARNING",
            f"tool patches: _local/patch_probe/1.0+galaxy0 security patch applied from {where}, advisory partial_fix still open",
        )
    ]


def test_mismatched_unit_logs_its_mismatch_and_advisory(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    tool = write_tool(tmp_path / "t.xml", PROBE_TOOL.replace("echo $label", 'echo "$label"'))
    doc = security_doc(QUOTE_LABEL, advisory=APPLIED_ADVISORY)
    db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: doc}, codes=CODES))
    with caplog.at_level(logging.DEBUG, logger="galaxy.tool_util.patches"):
        assert db.apply_patches(tool) is tool
    assert [(s.state, s.advisory.code if s.advisory else None) for s in patch_states(tool)] == [
        ("mismatch", "revision_mismatch"),
        ("advisory", "partial_fix"),
    ]
    logged = [(r.levelname, r.getMessage()) for r in caplog.records if "patch_probe" in r.getMessage()]
    assert [level for level, _ in logged] == ["WARNING", "WARNING"]
    assert " security patch mismatch from " in logged[0][1]
    assert logged[1][1].endswith(f"security advisory partial_fix from test-patches:patches/{LOCAL_PROBE}")


# --- checks on the loaded tool: states and the warning ---

ABSENT_REASON = ABSENT_BODY["reason"]
PRESENT_REASON = PRESENT_BODY["reason"]
# fixed some other way: QUOTE_LABEL mismatches, ABSENT_CHECK passes
OTHERWISE_FIXED_TOOL = PROBE_TOOL.replace("echo $label >>", 'echo -- "$label" >>')
# QUOTE_LABEL's anchor twice: the op mismatches, ABSENT_CHECK fails
TWICE_TOOL = PROBE_TOOL.replace("echo $label >> '$output1'", "echo $label >> '$output1' &&\necho $label >> '$output1'")
NO_ANCHOR_OP = text_op("absent anchor", "x")
PARTIAL_FIX_ADVISORY = {**ADVISORY, "code": "partial_fix"}


def checks_of(tool_source: ToolSource) -> list[tuple[str, str, str | None, list[str]]]:
    return [(s.state, s.collection.name, s.checks, s.failed_checks) for s in patch_states(tool_source)]


def exposed_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and " is exposed: " in r.getMessage()
    ]


def test_failing_checks_give_an_exposed_state(tmp_path: Path, probe: XmlToolSource) -> None:
    root = write_collection(tmp_path / "c", {LOCAL_PROBE: security_doc(QUOTE_LABEL, checks=CHECKS)})
    db = load_db(root)

    patched = db.apply_patches(probe)

    # the tool loads, patched, and its states say what still fails
    assert "echo '$label' >>" in command_text(patched.parse_command())
    assert checks_of(patched) == [
        ("applied", "test-patches", "failed", [PRESENT_REASON]),
        ("exposed", "test-patches", "failed", [PRESENT_REASON]),
    ]
    assert patched.patch_state is not None and patched.patch_state.digest == db.tool_digest(LOCAL_KEY)
    applied, exposed = patches_as_dicts(patched.patch_state) or []
    assert exposed == {
        "state": "exposed",
        "kind": "security",
        "key": "_local/patch_probe/1.0+galaxy0",
        "collection": {"name": "test-patches", "version": "2026.11.25"},
        "path": f"patches/{LOCAL_PROBE}",
        "digest": hashlib.sha256((root / "patches" / LOCAL_PROBE).read_bytes()).hexdigest(),
        "upstream": [
            {
                **UPSTREAM,
                "kind": None,
                "subset": None,
                "merge_state": None,
                "dropped": None,
                "variant": None,
            }
        ],
        "reproducibility": "unusual_inputs",
        "reproducibility_doc": DOC,
        "changes_dependencies": False,
        "advisory": None,
        "detail": None,
        "shadowed": [],
        "checks": "failed",
        "failed_checks": [PRESENT_REASON],
    }
    assert applied == {**exposed, "state": "applied"}


def test_passing_checks_are_recorded_on_the_applied_state(tmp_path: Path, probe: XmlToolSource) -> None:
    root = write_collection(tmp_path / "c", {LOCAL_PROBE: security_doc(QUOTE_LABEL, checks=PASSING_CHECKS)})
    patched = load_db(root).apply_patches(probe)
    assert checks_of(patched) == [("applied", "test-patches", "passed", [])]
    (as_dict,) = patches_as_dicts(patched.patch_state) or []
    assert (as_dict["checks"], as_dict["failed_checks"]) == ("passed", [])


def test_a_mismatch_whose_checks_pass_was_fixed_some_other_way(tmp_path: Path) -> None:
    tool = write_tool(tmp_path / "tools" / "probe.xml", OTHERWISE_FIXED_TOOL)
    root = write_collection(tmp_path / "c", {LOCAL_PROBE: security_doc(QUOTE_LABEL, checks=PASSING_CHECKS)})
    patched = load_db(root).apply_patches(tool)
    assert patched is tool
    assert checks_of(patched) == [("mismatch", "test-patches", "passed", [])]


def test_a_file_without_checks_has_no_checks_outcome(tmp_path: Path, probe: XmlToolSource) -> None:
    patched = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: security_doc(QUOTE_LABEL)})).apply_patches(probe)
    assert checks_of(patched) == [("applied", "test-patches", None, [])]


def test_a_policy_cap_with_failing_checks_is_exposed(tmp_path: Path, probe: XmlToolSource) -> None:
    root = write_collection(tmp_path / "c", {LOCAL_PROBE: security_doc(QUOTE_LABEL, checks=PASSING_CHECKS)})
    patched = load_db(root, reproducibility="rejects_inputs").apply_patches(probe)
    assert patched is probe
    assert checks_of(patched) == [
        ("advisory", "test-patches", "failed", [ABSENT_REASON]),
        ("exposed", "test-patches", "failed", [ABSENT_REASON]),
    ]


def test_a_guard_failure_with_failing_checks_is_exposed(tmp_path: Path) -> None:
    tool = guarded_probe(tmp_path, script=None)
    patched = guarded_db(tmp_path, checks=PASSING_CHECKS).apply_patches(tool)
    assert patched is tool
    assert checks_of(patched) == [
        ("mismatch", "test-patches", "failed", [ABSENT_REASON]),
        ("exposed", "test-patches", "failed", [ABSENT_REASON]),
    ]


def test_checks_belong_to_the_security_unit(tmp_path: Path, probe: XmlToolSource) -> None:
    doc = {**MIXED_SECURITY_AND_COMPAT, "checks": CHECKS}
    patched = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: doc})).apply_patches(probe)
    assert [(s.kind, s.state, s.checks) for s in patch_states(patched)] == [
        ("security", "applied", "failed"),
        ("compat", "applied", None),
        ("security", "exposed", "failed"),
    ]


def test_each_file_with_failing_checks_gives_its_own_exposed_state(
    tmp_path: Path, probe: XmlToolSource, caplog: pytest.LogCaptureFixture
) -> None:
    first = write_collection(
        tmp_path / "first", {LOCAL_PROBE: security_doc(NO_ANCHOR_OP, checks=PASSING_CHECKS)}, name="first"
    )
    second = write_collection(
        tmp_path / "second", {LOCAL_PROBE: security_doc(QUOTE_LABEL, checks=CHECKS)}, name="second"
    )
    db = load_db(first, second)

    with caplog.at_level(logging.WARNING, logger="galaxy.tool_util.patches"):
        patched = db.apply_patches(probe)

    states = patch_states(patched)
    assert checks_of(patched) == [
        ("mismatch", "first", "failed", [ABSENT_REASON]),
        ("exposed", "first", "failed", [ABSENT_REASON]),
        ("exposed", "second", "failed", [ABSENT_REASON, PRESENT_REASON]),
    ]
    # the supplier's states name the collections it shadows; the shadowed file's exposed state names the supplier
    assert [shadowed_of(s) for s in states] == [refs("second"), refs("second"), []]
    assert [s.detail for s in states[1:]] == [None, "shadowed by first 2026.11.25"]
    assert [s.path for s in states[1:]] == [f"patches/{LOCAL_PROBE}"] * 2
    assert patched.patch_state is not None and patched.patch_state.digest == db.tool_digest(LOCAL_KEY)
    assert exposed_warnings(caplog) == [
        (
            f"tool patches: _local/patch_probe/1.0+galaxy0 is exposed: first 2026.11.25 patches/{LOCAL_PROBE} fails"
            f' "{ABSENT_REASON}"; second 2026.11.25 patches/{LOCAL_PROBE} fails "{ABSENT_REASON}", "{PRESENT_REASON}"'
        )
    ]


@pytest.mark.parametrize(
    "site_doc,site_state",
    [
        pytest.param(security_doc(**ADVISORY_ONLY, advisory=PARTIAL_FIX_ADVISORY), "advisory", id="advisory_only"),
        pytest.param(security_doc(NO_ANCHOR_OP), "mismatch", id="ops_mismatch"),
    ],
)
def test_a_shadowed_collection_whose_fix_is_missing_is_exposed(
    tmp_path: Path, probe: XmlToolSource, site_doc: dict[str, Any], site_state: str
) -> None:
    site = write_collection(tmp_path / "site", {LOCAL_PROBE: site_doc}, name="site", codes=CODES)
    public = write_collection(
        tmp_path / "public", {LOCAL_PROBE: security_doc(QUOTE_LABEL, checks=PASSING_CHECKS)}, name="public"
    )

    patched = load_db(site, public).apply_patches(probe)

    assert patched is probe
    *site_states, exposed = patch_states(patched)
    assert {s.state for s in site_states} == {site_state}
    assert all((s.collection.name, s.checks, shadowed_of(s)) == ("site", None, refs("public")) for s in site_states)
    assert (exposed.state, exposed.kind, exposed.collection.name, exposed.path) == (
        "exposed",
        "security",
        "public",
        f"patches/{LOCAL_PROBE}",
    )
    assert (exposed.failed_checks, exposed.detail, exposed.shadowed) == (
        [ABSENT_REASON],
        "shadowed by site 2026.11.25",
        [],
    )
    assert (exposed.reproducibility, exposed.upstream[0].pr) == ("unusual_inputs", 1)


@pytest.mark.parametrize("fix", [QUOTE_LABEL, text_op("echo $label >>", 'echo -- "$label" >>')], ids=["same", "other"])
def test_a_site_file_that_fixes_the_tool_passes_the_shadowed_checks(
    tmp_path: Path, probe: XmlToolSource, fix: dict[str, Any]
) -> None:
    site = write_collection(tmp_path / "site", {LOCAL_PROBE: security_doc(fix)}, name="site")
    public = write_collection(
        tmp_path / "public", {LOCAL_PROBE: security_doc(QUOTE_LABEL, checks=PASSING_CHECKS)}, name="public"
    )
    patched = load_db(site, public).apply_patches(probe)
    # the shadowed file's passing checks give it no state of its own while the supplier reports one
    assert checks_of(patched) == [("applied", "site", None, [])]


@pytest.mark.parametrize(
    "doc,runs",
    [
        pytest.param(security_doc({**QUOTE_LABEL, "note": "x"}, checks=PASSING_CHECKS), True, id="unknown_op_key"),
        pytest.param(security_doc(QUOTE_LABEL, reproducibility="x", checks=PASSING_CHECKS), True, id="bad_level"),
        pytest.param(
            {**MIXED_SECURITY_AND_COMPAT, "needed_from": None, "checks": PASSING_CHECKS},
            True,
            id="mixed_no_needed_from",
        ),
        pytest.param(
            security_doc({**QUOTE_LABEL, "note": "x"}, checks=[*PASSING_CHECKS, {"absent": {"path": "command"}}]),
            False,
            id="invalid_check",
        ),
        pytest.param({**compat_doc(QUOTE_LABEL), "checks": PASSING_CHECKS}, False, id="compat_file_with_checks"),
        pytest.param("kind: [", False, id="not_yaml"),
    ],
)
def test_checks_of_a_shadowed_file_that_fails_to_load_still_run(
    tmp_path: Path, probe: XmlToolSource, doc: Any, runs: bool
) -> None:
    # a site collection first, with a file whose ops leave the tool as it is: it supplies the patch, so the broken
    # file doesn't keep the tool from loading
    site = write_collection(tmp_path / "site", {LOCAL_PROBE: security_doc(NO_ANCHOR_OP)}, name="site")
    db = load_db(site, write_collection(tmp_path / "broken", {LOCAL_PROBE: doc}, name="broken"))

    patched = db.apply_patches(probe)

    states = [s for s in patch_states(patched) if s.collection.name == "broken"]
    if not runs:
        assert states == []
        return
    (state,) = states
    assert (state.state, state.kind, state.checks, state.failed_checks) == (
        "exposed",
        "security",
        "failed",
        [ABSENT_REASON],
    )
    assert state.detail == "shadowed by site 2026.11.25; the file doesn't load, only its checks ran"
    raw = (tmp_path / "broken" / "patches" / LOCAL_PROBE).read_bytes()
    assert (state.digest, state.upstream, state.reproducibility) == (hashlib.sha256(raw).hexdigest(), [], None)
    # on a tool the checks pass on, the broken file shows nothing
    fixed = db.apply_patches(write_tool(tmp_path / "fixed" / "probe.xml", OTHERWISE_FIXED_TOOL))
    assert [s for s in patch_states(fixed) if s.collection.name == "broken"] == []


@pytest.mark.parametrize(
    "tool,checks,failed",
    [
        pytest.param(PROBE_TOOL, "failed", [ABSENT_REASON], id="failing"),
        pytest.param(OTHERWISE_FIXED_TOOL, "passed", [], id="passing"),
    ],
)
def test_a_shadowed_file_shows_when_the_supplier_reports_nothing(
    tmp_path: Path, tool: str, checks: str, failed: list[str]
) -> None:
    tool_source = write_tool(_hg_dir(tmp_path, DIRSTATE_V1, "store\n") / "tools" / "probe.xml", tool)
    first = write_collection(
        tmp_path / "first", {f"{SHED_PROBE}/@ffffffffffff.yml": security_doc(OVERRIDE_OP)}, name="first"
    )
    second = write_collection(
        tmp_path / "second", {f"{SHED_PROBE}.yml": security_doc(QUOTE_LABEL, checks=PASSING_CHECKS)}, name="second"
    )

    patched = load_db(first, second).apply_patches(tool_source, guid=SHED_GUID)

    assert patched is tool_source
    states = patch_states(patched)
    assert [(s.state, s.kind, s.collection.name, s.checks, s.failed_checks) for s in states] == [
        ("shadowed", "security", "second", checks, failed),
        *([("exposed", "security", "second", checks, failed)] if failed else []),
    ]
    assert states[0].detail == "first 2026.11.25 supplies this tool's patches and has no usable file for it"
    assert (states[0].path, states[0].reproducibility, states[0].shadowed) == (
        f"patches/{SHED_PROBE}.yml",
        "unusual_inputs",
        [],
    )


@pytest.mark.parametrize(
    "doc,kind",
    [
        pytest.param(compat_doc(QUOTE_LABEL), "compat", id="compat"),
        pytest.param(python2to3_doc(NE_OP), "python2to3", id="python2to3"),
        pytest.param(MIXED_SECURITY_AND_COMPAT, "security", id="mixed_with_security_ops"),
        pytest.param(MIXED_WITHOUT_SECURITY_OPS, "python2to3", id="mixed_without_security_ops"),
        pytest.param(
            {**MIXED_WITHOUT_SECURITY_OPS, "advisory": {**ADVISORY, "kind": "security"}},
            "security",
            id="mixed_with_a_security_advisory",
        ),
        pytest.param(security_doc(**ADVISORY_ONLY, advisory=ADVISORY), "security", id="advisory_only"),
    ],
)
def test_a_shadowed_state_takes_the_files_security_kind_or_its_first(
    tmp_path: Path, doc: dict[str, Any], kind: str
) -> None:
    # a file for another changeset gives no state
    first = write_collection(
        tmp_path / "first", {f"{SHED_PROBE}/@ffffffffffff.yml": security_doc(OVERRIDE_OP)}, name="first"
    )
    second = write_collection(tmp_path / "second", {f"{SHED_PROBE}.yml": doc}, name="second")
    db = load_db(first, second, galaxy_series="26.1")
    patched = db.apply_patches(shed_repo_tool(tmp_path), guid=SHED_GUID)
    assert [(s.state, s.kind, s.checks) for s in patch_states(patched)] == [("shadowed", kind, None)]


@pytest.mark.parametrize(
    "override_for",
    ["this_content", "other_content", "any_content", "broken", "broken_with_checks", "broken_with_checks_alone"],
)
def test_a_shadowed_collection_runs_the_checks_of_its_file_for_this_changeset(
    tmp_path: Path, override_for: str
) -> None:
    tool = shed_repo_tool(tmp_path)
    sha256 = {"this_content": sha256_text(tool.to_string()), "other_content": "0" * 64}
    advisory = {**PARTIAL_FIX_ADVISORY, "expanded_sha256": sha256.get(override_for)}
    override_check = {"present": {"path": "help", "pattern": "never", "reason": "from the override"}}
    override = security_doc(OVERRIDE_OP, checks=[override_check], advisory={k: v for k, v in advisory.items() if v})
    if override_for.startswith("broken"):
        # an override that fails to load (an unknown op key); an invalid check leaves it no checks of its own
        broken_checks = (
            [override_check] if override_for.startswith("broken_with_checks") else [{"absent": {"path": "help"}}]
        )
        override = {**override, "ops": [{**OVERRIDE_OP, "note": "x"}], "checks": broken_checks}
    version_check = {"present": {"path": "help", "pattern": "never", "reason": "from the version file"}}
    first = write_collection(tmp_path / "first", {f"{SHED_PROBE}.yml": security_doc(QUOTE_LABEL)}, name="first")
    files = {OVERRIDE_REL: override}
    if override_for != "broken_with_checks_alone":
        files[f"{SHED_PROBE}.yml"] = security_doc(QUOTE_LABEL, checks=[version_check])
    second = write_collection(tmp_path / "second", files, name="second", codes=CODES)
    db = load_db(first, second)

    patched = db.apply_patches(tool, guid=SHED_GUID)

    # only the shadowed collection has overrides, and its override decides which checks run
    assert db.changeset_for(SHED_KEY, str(tool.source_path)) == NODE_HEX
    *_, exposed = patch_states(patched)
    # a shadowed override that doesn't load gives way to the version file; without one its checks run
    from_override = override_for in ("this_content", "any_content", "broken_with_checks_alone")
    assert exposed.failed_checks == ["from the override" if from_override else "from the version file"]
    assert exposed.path == (f"patches/{OVERRIDE_REL}" if from_override else f"patches/{SHED_PROBE}.yml")


@pytest.mark.parametrize("version_file", ["compat", "security"])
def test_a_mismatching_override_with_a_version_file_that_fails_to_load(tmp_path: Path, version_file: str) -> None:
    tool = shed_repo_tool(tmp_path)
    advisory = {**PARTIAL_FIX_ADVISORY, "expanded_sha256": sha256_text(tool.to_string())}
    override_check = {"present": {"path": "help", "pattern": "never", "reason": "from the override"}}
    override = security_doc(text_op("absent anchor", "x"), checks=[override_check], advisory=advisory)
    make_doc = compat_doc if version_file == "compat" else security_doc
    files = {OVERRIDE_REL: override, f"{SHED_PROBE}.yml": make_doc({**QUOTE_LABEL, "note": "x"})}
    db = load_db(write_collection(tmp_path / "c", files, name="c", codes=CODES))

    if version_file == "security":
        # with the override mismatched, the version file would supply the patch
        assert refusal(db, tool, guid=SHED_GUID) == refusal_line(f"{SHED_PROBE}.yml", "c", SHED_PROBE)
        return
    # the override's mismatch stays reported, and its checks run
    states = patch_states(db.apply_patches(tool, guid=SHED_GUID))
    assert [(s.state, s.path, s.checks, s.failed_checks) for s in states] == [
        ("mismatch", f"patches/{OVERRIDE_REL}", "failed", ["from the override"]),
        ("advisory", f"patches/{OVERRIDE_REL}", "failed", ["from the override"]),
        ("exposed", f"patches/{OVERRIDE_REL}", "failed", ["from the override"]),
    ]


def test_an_exposed_tool_warns_once_per_exposure(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    db = load_db(write_collection(tmp_path / "c", {LOCAL_PROBE: security_doc(QUOTE_LABEL, checks=CHECKS)}))
    where = f"test-patches 2026.11.25 patches/{LOCAL_PROBE}"

    with caplog.at_level(logging.DEBUG, logger="galaxy.tool_util.patches"):
        for name in ("first", "second"):
            assert "exposed" in states_of(db.apply_patches(write_tool(tmp_path / name / "probe.xml")))
        twice = db.apply_patches(write_tool(tmp_path / "twice" / "probe.xml", TWICE_TOOL))
        again = db.apply_patches(write_tool(tmp_path / "again" / "probe.xml"))

    assert states_of(twice) == ["mismatch", "exposed"] and states_of(again) == ["applied", "exposed"]
    # a changed exposure warns again, a repeated one doesn't
    assert exposed_warnings(caplog) == [
        f'tool patches: _local/patch_probe/1.0+galaxy0 is exposed: {where} fails "{PRESENT_REASON}"',
        f'tool patches: _local/patch_probe/1.0+galaxy0 is exposed: {where} fails "{ABSENT_REASON}", "{PRESENT_REASON}"',
    ]
    # each exposed state is logged at debug
    debug = [
        r.getMessage() for r in caplog.records if r.levelno == logging.DEBUG and " exposed from " in r.getMessage()
    ]
    assert (
        debug
        == [f"tool patches: _local/patch_probe/1.0+galaxy0 security exposed from test-patches:patches/{LOCAL_PROBE}"]
        * 4
    )


def test_recorded_exposed_states_warn_once_with_the_tools_patched_here(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    collection = write_collection(tmp_path / "c", {LOCAL_PROBE: security_doc(QUOTE_LABEL, checks=CHECKS)})
    db = load_db(collection)
    where = f"test-patches 2026.11.25 patches/{LOCAL_PROBE}"
    warning = f'tool patches: _local/patch_probe/1.0+galaxy0 is exposed: {where} fails "{PRESENT_REASON}"'

    with caplog.at_level(logging.WARNING, logger="galaxy.tool_util.patches"):
        recorded = db.apply_patches(write_tool(tmp_path / "t" / "probe.xml")).patch_state
        assert recorded is not None
        db.warn_exposed(recorded)
        # a tool source store's index entry, read by a process with its own database
        stored = ToolPatchInfo.model_validate_json(recorded.model_dump_json())
        other = load_db(collection)
        other.warn_exposed(stored)
        other.warn_exposed(stored)
        # nothing to warn about without an exposed state or without the key the states were recorded under
        third = load_db(collection)
        third.warn_exposed(stored.model_copy(update={"states": stored.states[:1]}))
        third.warn_exposed(stored.model_copy(update={"key": None}))

    assert [s.state for s in recorded.states] == ["applied", "exposed"]
    assert exposed_warnings(caplog) == [warning, warning]


def test_patch_states_read_back_their_own_dump(tmp_path: Path) -> None:
    # a dump of the states writes an upstream entry's absent fields as null, and whoever stores the states (a tool
    # source index, a tool panel entry, a consumer of the package) validates that dump again; a patch file may not
    # hold those nulls
    upstream = [UPSTREAM, {**UPSTREAM, "pr": 2, **UPSTREAM_PROVENANCE, "kind": "security"}]
    collection = write_collection(tmp_path / "c", {LOCAL_PROBE: security_doc(QUOTE_LABEL, upstream=upstream)})
    recorded = load_db(collection).apply_patches(write_tool(tmp_path / "t" / "probe.xml")).patch_state
    assert recorded is not None
    assert all(isinstance(u, UpstreamInfo) for u in recorded.states[0].upstream)
    dumped = recorded.model_dump(mode="json")
    assert dumped["states"][0]["upstream"][0]["merge_state"] is None
    assert dumped["states"][0]["upstream"][1]["merge_state"] == UPSTREAM_PROVENANCE["merge_state"]
    read_back = ToolPatchInfo.model_validate(dumped)
    assert read_back == recorded
    # the nulls read back as written, so a dump of what was set still holds them
    assert (
        read_back.model_dump(mode="json", exclude_unset=True)["states"][0]["upstream"]
        == dumped["states"][0]["upstream"]
    )
    assert ToolPatchInfo.model_validate_json(recorded.model_dump_json()) == recorded
    assert [PatchState.model_validate(state) for state in patches_as_dicts(recorded) or []] == recorded.states
    with pytest.raises(ValidationError) as e:
        PatchFile.model_validate(security_doc(QUOTE_LABEL, upstream=[{**UPSTREAM, "merge_state": None}]))
    assert error_locs(e.value) == [("upstream", 0, "merge_state")]


def test_a_patch_file_dumped_without_nulls_validates_back() -> None:
    patch = PatchFile.model_validate(security_doc(QUOTE_LABEL, upstream=[UPSTREAM], advisory=ADVISORY))
    with pytest.raises(ValidationError):
        PatchFile.model_validate(patch.model_dump())
    assert PatchFile.model_validate(patch.model_dump(exclude_none=True)) == patch


def format_models_reached(model: Any, seen: set[Any] | None = None) -> list[str]:
    """The patch file models a model's fields can hold, at any depth."""
    seen = set() if seen is None else seen
    if model in seen:
        return []
    seen.add(model)
    found: list[str] = []
    if isinstance(model, type) and issubclass(model, BaseModel):
        if issubclass(model, FormatModel):
            return [model.__name__]
        for field_info in model.model_fields.values():
            found += format_models_reached(field_info.annotation, seen)
    else:
        for arg in get_args(model):
            found += format_models_reached(arg, seen)
    return found


@pytest.mark.parametrize("model", [ToolPatchInfo, ToolPatchCollectionsSummary])
def test_runtime_models_hold_no_patch_file_models(model: Any) -> None:
    # the runtime state follows its own rules, not the patch file's
    assert format_models_reached(model) == []


def test_summary_counts_exposed_and_shadowed_states(tmp_path: Path) -> None:
    # a file for another changeset gives no state
    first = write_collection(
        tmp_path / "first", {f"{SHED_PROBE}/@ffffffffffff.yml": security_doc(OVERRIDE_OP)}, name="first"
    )
    second = write_collection(
        tmp_path / "second", {f"{SHED_PROBE}.yml": security_doc(QUOTE_LABEL, checks=PASSING_CHECKS)}, name="second"
    )
    db = load_db(first, second)
    db.apply_patches(shed_repo_tool(tmp_path), guid=SHED_GUID)
    assert db.summary().endswith(
        "; applied 0, already_applied 0, mismatch 0, skipped 0, advisory 0, exposed 1, shadowed 1"
    )


def test_holder_files_without_checks_cost_no_evaluation(
    tmp_path: Path, probe: XmlToolSource, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []
    evaluate = failed_checks

    def counting(root: Any, checks: Any) -> list[str]:
        calls.append(len(checks))
        return evaluate(root, checks)

    monkeypatch.setattr(patch_database, "failed_checks", counting)
    first = write_collection(tmp_path / "first", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}, name="first")
    second = write_collection(tmp_path / "second", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}, name="second")
    db = load_db(first, second)
    db.apply_patches(probe)
    db.apply_patches(
        write_tool(tmp_path / "other" / "other.xml", PROBE_TOOL.replace('id="patch_probe"', 'id="no_file"'))
    )
    assert calls == []
    write_collection(second, {LOCAL_PROBE: security_doc(QUOTE_LABEL, checks=CHECKS)}, name="second")
    load_db(first, second).apply_patches(write_tool(tmp_path / "again" / "probe.xml"))
    assert calls == [2]


# --- checks: the digest ---


def digest_after(root: Path, rel: str, doc: dict[str, Any], *roots: Path, **kwds: Any) -> str | None:
    """The key's digest once ``rel`` in ``root`` holds ``doc``, with the collections ``roots`` in order."""
    (root / "patches" / rel).write_text(yaml.safe_dump(doc))
    return load_db(*roots).tool_digest(kwds.get("key", LOCAL_KEY), kwds.get("tool_path"))


@pytest.mark.parametrize("holder", ["supplier", "shadowed"])
def test_digest_follows_a_check_in_any_collection(tmp_path: Path, holder: str) -> None:
    first = write_collection(tmp_path / "first", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}, name="first")
    second = write_collection(tmp_path / "second", {LOCAL_PROBE: security_doc(QUOTE_LABEL)}, name="second")
    root = first if holder == "supplier" else second
    unchanged = load_db(first, second).tool_digest(LOCAL_KEY)
    assert load_db(first, second).tool_digest(LOCAL_KEY) == unchanged

    added = digest_after(root, LOCAL_PROBE, security_doc(QUOTE_LABEL, checks=[ABSENT_CHECK]), first, second)
    changed_check = {"absent": {**ABSENT_BODY, "pattern": r"echo \$label"}}
    changed = digest_after(root, LOCAL_PROBE, security_doc(QUOTE_LABEL, checks=[changed_check]), first, second)
    assert len({unchanged, added, changed}) == 3
    assert load_db(first, second).tool_digest(LOCAL_KEY) == changed


@pytest.mark.parametrize("holder", ["supplier", "shadowed"])
def test_digest_matches_the_one_recorded_with_checks(tmp_path: Path, holder: str) -> None:
    tool = shed_repo_tool(tmp_path)
    checked = security_doc(OVERRIDE_OP, checks=[PRESENT_CHECK])
    files = {"supplier": {OVERRIDE_REL: checked}, "shadowed": {f"{SHED_PROBE}.yml": security_doc(QUOTE_LABEL)}}
    first = write_collection(tmp_path / "first", files[holder], name="first")
    second = write_collection(
        tmp_path / "second", {OVERRIDE_REL: checked, f"{SHED_PROBE}.yml": security_doc(QUOTE_LABEL)}, name="second"
    )
    db = load_db(first, second)

    patched = db.apply_patches(tool, guid=SHED_GUID)

    assert "exposed" in states_of(patched) and patched.patch_state is not None
    assert patched.patch_state.digest == db.tool_digest(SHED_KEY, str(tool.source_path))
    # the changeset counts as soon as one collection has an override for it
    assert patched.patch_state.digest != db.digest_for(SHED_KEY, None)


def test_digest_of_a_shadowed_only_file(tmp_path: Path) -> None:
    tool = shed_repo_tool(tmp_path)
    first = write_collection(
        tmp_path / "first", {f"{SHED_PROBE}/@ffffffffffff.yml": security_doc(OVERRIDE_OP)}, name="first"
    )
    second = write_collection(tmp_path / "second", {f"{SHED_PROBE}.yml": security_doc(QUOTE_LABEL)}, name="second")
    path = str(tool.source_path)
    before = load_db(first, second).tool_digest(SHED_KEY, path)
    assert before is not None and load_db(first).tool_digest(SHED_KEY, path) is None
    doc = security_doc(QUOTE_LABEL, checks=[ABSENT_CHECK])
    assert digest_after(second, f"{SHED_PROBE}.yml", doc, first, second, key=SHED_KEY, tool_path=path) != before
