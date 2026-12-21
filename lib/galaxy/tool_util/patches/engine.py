"""Classify and apply patch ops on a macro-expanded tool tree."""

import copy
import logging
from dataclasses import (
    dataclass,
    field,
)
from typing import (
    Any,
    cast,
    Final,
    List,
    Literal,
    NamedTuple,
    Optional,
    Sequence,
    Tuple,
)

from lxml import etree
from typing_extensions import assert_never

from galaxy.tool_util.parameters.factory import input_models_for_tool_source
from galaxy.tool_util.parser.xml import (
    XmlPagesSource,
    XmlToolSource,
)
from galaxy.util import ElementTree
from .model import (
    AddElement,
    CHANGE_KINDS,
    ChangeKind,
    OpBody,
    PatchFile,
    PatchOp,
    RemoveElement,
    ReplaceElement,
    ReplaceText,
)
from .xmlutil import (
    canon,
    canon_fragment,
    element_children,
    find,
    parse_fragment,
    remove_keeping_tail,
    SINGLETON_TAGS,
)

log = logging.getLogger(__name__)

Classification = Literal["pre", "post", "neither"]
UnitStateName = Literal["applied", "already_applied", "mismatch"]

PRE: Final = "pre"
POST: Final = "post"
NEITHER: Final = "neither"
APPLIED: Final = "applied"
ALREADY_APPLIED: Final = "already_applied"
MISMATCH: Final = "mismatch"
SKIPPED: Final = "skipped"
PARAMETER_MODEL_CHANGED = "parameter model changed"


def _spans(text: str, needle: str) -> List[Tuple[int, int]]:
    out = []
    i = text.find(needle)
    while i >= 0:
        out.append((i, i + len(needle)))
        i = text.find(needle, i + len(needle))
    return out


def _outside(text: str, old: str, new: str) -> int:
    """Occurrences of old not contained in an occurrence of new."""
    news = _spans(text, new)
    return sum(1 for a, b in _spans(text, old) if not any(x <= a and b <= y for x, y in news))


def _position_index(parent: etree._Element, position: str) -> Optional[int]:
    """Insertion index for position, or None unless the anchor is exactly one direct child."""
    children = list(parent)
    if position == "first":
        return 0
    if position == "last":
        return len(children)
    side, _, child_path = position.partition(":")
    hits = [c for c in parent.findall(child_path) if c.getparent() is parent]
    if len(hits) != 1:
        return None
    i = children.index(hits[0])
    return i if side == "before" else i + 1


def _canon_matches(root: etree._Element, path: str, fragment: str) -> List[etree._Element]:
    c_fragment = canon_fragment(fragment)
    return [c for c in find(root, path) if canon(c) == c_fragment]


def _classify_replace_text(root: etree._Element, body: ReplaceText) -> Classification:
    texts = [e.text or "" for e in find(root, body.path)]
    if not texts:
        return NEITHER
    n = body.occurrences
    if sum(t.count(body.new) for t in texts) == n and not any(_outside(t, body.old, body.new) for t in texts):
        return POST
    if sum(t.count(body.old) for t in texts) == n:
        return PRE
    return NEITHER


def _classify_replace_element(root: etree._Element, body: ReplaceElement) -> Classification:
    candidates = find(root, body.path)
    if any(c is root for c in candidates):
        return NEITHER
    c_old, c_new = canon_fragment(body.old), canon_fragment(body.new)
    keyed = [(c, canon(c)) for c in candidates]
    news = [c for c, k in keyed if k == c_new]
    olds = [c for c, k in keyed if k == c_old]
    olds_outside = [c for c in olds if not any(a in news for a in c.iterancestors())]
    if len(news) == body.occurrences and not olds_outside:
        return POST
    if len(olds) == body.occurrences:
        return PRE
    return NEITHER


def _classify_add_element(root: etree._Element, body: AddElement) -> Classification:
    parents = find(root, body.parent)
    if len(parents) != body.occurrences:
        return NEITHER
    c_new = canon_fragment(body.new)
    has = [any(canon(ch) == c_new for ch in element_children(p)) for p in parents]
    if all(has):
        return POST
    if any(has):
        return NEITHER
    tag = parse_fragment(body.new).tag
    for p in parents:
        if tag in SINGLETON_TAGS and any(ch.tag == tag for ch in element_children(p)):
            return NEITHER
        if _position_index(p, body.position) is None:
            return NEITHER
    return PRE


def _classify_remove_element(root: etree._Element, body: RemoveElement) -> Classification:
    """POST only when ``path`` selects nothing; PRE when ``occurrences`` of what it selects equal ``old``.

    Any other selection is NEITHER: the tool root, or elements fewer or more of which than ``occurrences`` equal
    ``old``, such as an edited copy of the element (``<add value=";" preset="x"/>`` for ``<add value=";"/>``). So
    ``path`` must select only the elements to remove: one that also selects another element classifies as PRE, but
    once applied it still selects that element, so the op is not idempotent and its unit mismatches. A path that
    selects nothing reads as removed, even when it never matched the tool.
    """
    candidates = find(root, body.path)
    if any(c is root for c in candidates):
        return NEITHER
    if not candidates:
        return POST
    olds = _canon_matches(root, body.path, body.old)
    return PRE if len(olds) == body.occurrences else NEITHER


def classify(root: etree._Element, body: OpBody) -> Classification:
    """PRE, POST or NEITHER for one op; the post-image is checked first."""
    if isinstance(body, ReplaceText):
        return _classify_replace_text(root, body)
    if isinstance(body, ReplaceElement):
        return _classify_replace_element(root, body)
    if isinstance(body, AddElement):
        return _classify_add_element(root, body)
    if isinstance(body, RemoveElement):
        return _classify_remove_element(root, body)
    assert_never(body)


def _apply_replace_text(root: etree._Element, body: ReplaceText) -> None:
    for e in find(root, body.path):
        if e.text:
            e.text = e.text.replace(body.old, body.new)


def _apply_replace_element(root: etree._Element, body: ReplaceElement) -> None:
    for e in _canon_matches(root, body.path, body.old):
        new = parse_fragment(body.new)
        new.tail = e.tail
        parent = e.getparent()
        assert parent is not None
        parent.replace(e, new)


def _apply_add_element(root: etree._Element, body: AddElement) -> None:
    for p in find(root, body.parent):
        new = parse_fragment(body.new)
        i = _position_index(p, body.position)
        assert i is not None
        children = list(p)
        ref = children[i - 1] if i > 0 else None
        indent = (ref.tail if ref is not None else p.text) if children else None
        # Reuse the sibling indentation only; never duplicate real text.
        new.tail = indent if indent and not indent.strip() else None
        p.insert(i, new)


def _apply_remove_element(root: etree._Element, body: RemoveElement) -> None:
    for e in _canon_matches(root, body.path, body.old):
        remove_keeping_tail(e)


def apply_op(root: etree._Element, body: OpBody) -> None:
    """Apply one op in place; callers classify it as PRE first."""
    if isinstance(body, ReplaceText):
        _apply_replace_text(root, body)
    elif isinstance(body, ReplaceElement):
        _apply_replace_element(root, body)
    elif isinstance(body, AddElement):
        _apply_add_element(root, body)
    elif isinstance(body, RemoveElement):
        _apply_remove_element(root, body)
    else:
        assert_never(body)


def selector_counts(root: etree._Element, bodies: Sequence[OpBody]) -> List[int]:
    return [len(find(root, body.selector)) for body in bodies]


# Model fields a patch may change: what the tool form shows (help, label), what a boolean puts on the command line
# (truevalue, falsevalue) and the formats of data inputs (extensions). A conditional whose whens no longer match its
# boolean's truevalue or falsevalue still differs, in its whens' discriminators.
_IGNORED_KEYS = frozenset({"help", "label", "truevalue", "falsevalue", "extensions"})


def _without_ignored_keys(model: Any) -> Any:
    if isinstance(model, dict):
        return {key: _without_ignored_keys(value) for key, value in model.items() if key not in _IGNORED_KEYS}
    if isinstance(model, list):
        return [_without_ignored_keys(value) for value in model]
    return model


def _parameter_model(tree: ElementTree) -> Any:
    """Parameter model with validators, sanitizers and the fields in ``_IGNORED_KEYS`` stripped."""
    root = copy.deepcopy(tree.getroot())
    for el in list(root.iter("validator", "sanitizer")):
        parent = el.getparent()
        if parent is not None:
            parent.remove(el)
    for el in root.iter("options"):
        if "sanitize" in el.attrib:
            del el.attrib["sanitize"]
    source = XmlToolSource(cast(ElementTree, etree.ElementTree(root)))
    return _without_ignored_keys(input_models_for_tool_source(source).model_dump(mode="json"))


def _same_model(before: Any, after: Any) -> bool:
    """Equal, except options unknown before (None, e.g. from_file) may be filled in after."""
    if isinstance(before, dict) and isinstance(after, dict):
        if before.keys() != after.keys():
            return False
        return all((key == "options" and before[key] is None) or _same_model(before[key], after[key]) for key in before)
    if isinstance(before, list) and isinstance(after, list):
        return len(before) == len(after) and all(_same_model(b, a) for b, a in zip(before, after))
    return bool(before == after)


def _model_source(tree: ElementTree) -> Tuple[Optional[str], Optional[bytes]]:
    """What :func:`input_models_for_tool_source` reads: the root profile and the pages' ``<inputs>``."""
    root = tree.getroot()
    inputs = XmlPagesSource(root).input_elem
    return root.get("profile"), etree.tostring(inputs, with_tail=False) if inputs is not None else None


def parameter_model_changed(before: ElementTree, after: ElementTree) -> bool:
    if _model_source(before) == _model_source(after):
        return False
    try:
        pre = _parameter_model(before)
    except Exception as e:
        log.debug("parameter model unavailable for the unpatched tool, not checking it: %s", e)
        return False
    try:
        post = _parameter_model(after)
    except Exception:
        return True
    return not _same_model(pre, post)


@dataclass
class UnitResult:
    state: UnitStateName
    tree: Optional[ElementTree] = None
    detail: Optional[str] = None


class EarlierUnit(NamedTuple):
    """A unit of the same file whose change is in the tree (applied or already applied) when a later unit runs."""

    name: str
    bodies: Tuple[OpBody, ...]


def undone_detail(root: etree._Element, earlier: Sequence[EarlierUnit]) -> Optional[str]:
    """Why ``root`` no longer holds an earlier unit's change, or None when it holds every one.

    Each earlier op must still classify as POST. How many elements its selector matches may change: a later unit may
    add or remove elements the selector also matches, as long as the earlier op still reads as applied. A remove_element
    op reads as applied only while its path selects nothing, so a later unit may not add an element its path selects.
    """
    for unit in earlier:
        for i, body in enumerate(unit.bodies):
            classification = classify(root, body)
            if classification != POST:
                return f"undoes the earlier {unit.name} unit's op {i}: {classification}"
    return None


def evaluate_unit(tree: ElementTree, bodies: Sequence[OpBody], earlier: Sequence[EarlierUnit] = ()) -> UnitResult:
    """Evaluate one atomic unit of ops; the input tree is never mutated.

    ``earlier`` are the file's units whose change ``tree`` holds; a unit mismatches when, once applied, one of their
    ops no longer classifies as POST (see :func:`undone_detail`).
    """
    root = tree.getroot()
    classes = [classify(root, body) for body in bodies]
    if all(c == POST for c in classes):
        return UnitResult(ALREADY_APPLIED)
    if any(c != PRE for c in classes):
        return UnitResult(MISMATCH, detail=", ".join(f"op {i}: {c}" for i, c in enumerate(classes)))
    work = copy.deepcopy(tree)
    work_root = work.getroot()
    for i, body in enumerate(bodies):
        if classify(work_root, body) != PRE:
            return UnitResult(MISMATCH, detail=f"op {i} no longer applies after the earlier ops")
        apply_op(work_root, body)
    for i, body in enumerate(bodies):
        if classify(work_root, body) != POST:
            return UnitResult(MISMATCH, detail=f"op {i} is not idempotent")
    before = selector_counts(root, bodies)
    after = selector_counts(work_root, bodies)
    for i, body in enumerate(bodies):
        # an idempotent removal selects nothing after, so this catches a path that also selected elements inside the
        # removed ones
        expected = before[i] - body.occurrences if isinstance(body, RemoveElement) else before[i]
        if after[i] != expected:
            return UnitResult(
                MISMATCH, detail=f"op {i} selector matched {before[i]} elements before and {after[i]} after"
            )
    undone = undone_detail(work_root, earlier)
    if undone is not None:
        return UnitResult(MISMATCH, detail=undone)
    if parameter_model_changed(tree, work):
        return UnitResult(MISMATCH, detail=PARAMETER_MODEL_CHANGED)
    return UnitResult(APPLIED, tree=work)


def _series(value: str) -> Tuple[int, int]:
    major, minor = value.split(".")
    return int(major), int(minor)


def series_satisfied(needed_from: Optional[str], galaxy_series: Optional[str]) -> bool:
    """None for galaxy_series evaluates every op."""
    return galaxy_series is None or needed_from is None or _series(galaxy_series) >= _series(needed_from)


@dataclass
class PatchUnit:
    kind: ChangeKind
    ops: List[PatchOp] = field(default_factory=list)

    @property
    def skipped(self) -> bool:
        """Every op of this kind was gated out by needed_from."""
        return not self.ops


def plan_units(patch_file: PatchFile, galaxy_series: Optional[str]) -> List[PatchUnit]:
    """python2to3 ops, then security ops, then compat ops (CHANGE_KINDS order); ops gated out by needed_from are dropped."""
    units = []
    for kind in CHANGE_KINDS:
        ops = patch_file.ops_of_kind(kind)
        if not ops:
            continue
        active = [op for op in ops if series_satisfied(patch_file.op_needed_from(op), galaxy_series)]
        units.append(PatchUnit(kind=kind, ops=active))
    return units
