"""lxml helpers shared by the patch model and engine."""

import copy
import re
from functools import lru_cache
from typing import (
    Iterator,
    List,
    Optional,
    Tuple,
)
from xml.etree.ElementPath import xpath_tokenizer

from lxml import etree

SINGLETON_TAGS = frozenset(
    {"configfiles", "command", "inputs", "outputs", "tests", "requirements", "stdio", "help", "sanitizer", "valid"}
)
# Dependencies: the packages and containers a tool runs with. Galaxy reads them from the root's ``requirements``
# element, as its ``requirement`` and ``container`` children. The ``resource`` and ``credentials`` children of
# ``requirements``, which Galaxy also reads, are not dependencies.
DEPENDENCY_TAGS = frozenset({"requirements", "requirement", "container"})
ROOT_PATHS = (".", "")

_FRAGMENT_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
_ROOT_IDENTITY_ATTR = re.compile(r"(^|/)\.?/?@(id|version|profile|tool_type)\b")
_POSITION = re.compile(r"-?\d+")


def parse_fragment(text: str) -> etree._Element:
    """Parse a one-element XML fragment without entity resolution or network access."""
    return etree.fromstring(text.strip().encode("utf-8"), parser=_FRAGMENT_PARSER)


def fragment_has_doctype(el: etree._Element) -> bool:
    """Whether the text ``el`` was parsed from has a DOCTYPE, bare or with a DTD (entity declarations included).

    Read from the parsed document, not the text: a ``<!DOCTYPE`` inside CDATA or a comment is text, not a DOCTYPE.
    libxml2 keeps an internal subset for every DOCTYPE, also a bare one or one naming only an external DTD.
    """
    return el.getroottree().docinfo.internalDTD is not None


def fragment_has_entity_reference(el: etree._Element) -> bool:
    """Whether an entity reference is left in ``el``: the fragment parser doesn't resolve declared entities.

    The predefined entities (``&amp;``, ``&lt;``, ...) and character references are read as text, and an undeclared
    entity is an XML syntax error.
    """
    return any(True for _ in el.iter(etree.Entity))


def remove_keeping_tail(el: etree._Element) -> None:
    """Remove ``el`` from its parent, keeping any non-whitespace tail text in place."""
    parent = el.getparent()
    assert parent is not None
    if el.tail and el.tail.strip():
        prev = el.getprevious()
        if prev is not None:
            prev.tail = (prev.tail or "") + el.tail
        else:
            parent.text = (parent.text or "") + el.tail
    parent.remove(el)


def _normalized(el: etree._Element) -> etree._Element:
    el = copy.deepcopy(el)
    for c in list(el.iter(etree.Comment, etree.ProcessingInstruction)):
        parent = c.getparent()
        if parent is None:
            continue
        remove_keeping_tail(c)
    for e in el.iter():
        if e.text is not None and not e.text.strip() and len(e):
            e.text = None
        if e.tail is not None and not e.tail.strip():
            e.tail = None
    el.tail = None
    return el


def canon(el: etree._Element) -> bytes:
    """C14N bytes ignoring comments, whitespace-only text between children and tail."""
    return etree.tostring(_normalized(el), method="c14n")


@lru_cache(maxsize=4096)
def canon_fragment(text: str) -> bytes:
    return canon(parse_fragment(text))


def find(root: etree._Element, path: str) -> List[etree._Element]:
    if path in ROOT_PATHS:
        return [root]
    return list(root.findall(path))


def element_children(el: etree._Element) -> List[etree._Element]:
    return [c for c in el if isinstance(c.tag, str)]


def selector_is_valid(path: str) -> bool:
    """Whether lxml's ElementPath reads ``path``, and so does the Python tokenizer ``selector_tags`` uses.

    It is tried on a tool with a child, as the collection's lint does: lxml checks some tag names (such as ``{``)
    only when it compares them with an element. Python 3.10+'s tokenizer splits a tag at ``!`` where lxml's
    doesn't, so it can refuse a selector lxml reads (``{urn:x}a!b:c``).
    """
    if path in ROOT_PATHS:
        return True
    try:
        etree.fromstring("<tool><x/></tool>").findall(path)
        list(xpath_tokenizer(path))
    except (SyntaxError, KeyError, TypeError, ValueError):
        return False
    return True


def selector_outside_quotes(path: str) -> Iterator[str]:
    """The characters of ``path`` outside its quoted predicate values (``'...'`` or ``"..."``)."""
    quote: Optional[str] = None
    for c in path:
        if quote:
            quote = None if c == quote else quote
        elif c in "'\"":
            quote = c
        else:
            yield c


def selector_has_brace_outside_quotes(path: str) -> bool:
    """Whether ``path`` has a ``{`` outside a quoted predicate value: a namespaced name (``{urn:x}param``).

    Tool XML has no namespaced elements or attributes, and a quote inside the braces (``{urn:'x}param x``) would hide
    what follows from the white space scan.
    """
    return "{" in selector_outside_quotes(path)


def selector_has_whitespace_outside_quotes(path: str) -> bool:
    """Whether ``path`` has white space outside a quoted predicate value (``'...'`` or ``"..."``).

    lxml reads ``inputs/param x`` as a step with an empty tag name and raises only when it evaluates it; it accepts
    ``[@name = 'x']``, which selectors don't write, so that they keep one form.
    """
    return any(c.isspace() for c in selector_outside_quotes(path))


def _tokens(path: str) -> List[Tuple[str, str]]:
    """ElementPath's tokens of ``path``, without white space; raises SyntaxError (or KeyError, ValueError) on one it
    can't tokenize, such as a prefix without a namespace map."""
    return [t for t in xpath_tokenizer(path) if t != ("", "")]


def selector_tags(path: str) -> List[str]:
    """The tag names ``path``'s steps name, in order, predicates included (``[valid]``).

    Read from ElementPath's tokens, leaving out attribute names (after ``@``), compared values (after ``=`` or
    ``!=``), function names (before ``()``) and positions inside predicates (``[1]``, ``last()-1``). For a selector
    ``selector_is_valid`` accepts.
    """
    tokens = _tokens(path)
    names: List[str] = []
    depth = 0
    for i, (op, tag) in enumerate(tokens):
        depth += {"[": 1, "]": -1}.get(op, 0)
        if not tag:
            continue
        before = tokens[i - 1][0] if i else ""
        after = tokens[i + 1][0] if i + 1 < len(tokens) else ""
        if before in ("@", "=", "!=") or after == "()" or (depth and _POSITION.fullmatch(tag)):
            continue
        names.append(tag)
    return names


def _tag_is_valid(name: str) -> bool:
    try:
        etree.Element(name)
    except ValueError:
        return False
    return True


def invalid_selector_tags(path: str) -> List[str]:
    """The tag names in ``path`` lxml refuses as element names, in order (the rule of the collection's lint).

    ``selector_is_valid`` doesn't see them: once ``{`` is refused, lxml's ElementPath checks no tag name, and one it
    refuses (``inputs/9x``) just matches nothing.
    """
    return [name for name in selector_tags(path) if not _tag_is_valid(name)]


def selector_attributes(path: str) -> List[str]:
    """The attribute names ``path``'s predicates test (``[@name]``, ``[@name='v']``), in order. For a selector
    ``selector_is_valid`` accepts."""
    tokens = _tokens(path)
    return [tag for i, (_, tag) in enumerate(tokens) if tag and i and tokens[i - 1][0] == "@"]


def _attribute_is_valid(name: str) -> bool:
    try:
        etree.Element("x").set(name, "")
    except ValueError:
        return False
    return True


def invalid_selector_attributes(path: str) -> List[str]:
    """The attribute names in ``path``'s predicates lxml refuses to set, in order (the collection's lint's rule).

    ``selector_is_valid`` doesn't see them: once ``{`` is refused, lxml's ElementPath checks no attribute name, and one
    it refuses (``[@9x]``) just matches nothing.
    """
    return [name for name in selector_attributes(path) if not _attribute_is_valid(name)]


def selector_uses_not_equal(path: str) -> bool:
    """Whether ``path`` compares with ``!=`` outside a quoted value. lxml's ElementPath doesn't support it: such a
    selector matches nothing. For a selector ``selector_is_valid`` accepts."""
    # Python 3.10+'s tokenizer reads "!=" as one op. 3.8's and 3.9's (and lxml's) read "[@type!='x']" as the name
    # "type!" and "[.!='x']" as the name "!", each directly followed by "=": count that as "!=" too (white space
    # tokens kept, since "! =" isn't "!=" on 3.10 either), so every Python gives 3.10's answer.
    tokens = list(xpath_tokenizer(path))
    return any(
        op == "!=" or (tag.endswith("!") and i + 1 < len(tokens) and tokens[i + 1][0] == "=")
        for i, (op, tag) in enumerate(tokens)
    )


# The depths below the tool root that the elements a selector reaches may be at: (the lowest, whether every depth
# below it is possible too), or None when it reaches no element.
_Depths = Optional[Tuple[int, bool]]


def _step_depths(path: str, depths: _Depths) -> _Depths:
    """The depths ``path``'s steps reach from elements at ``depths``, read as lxml's ElementPath reads the steps."""
    if path in ROOT_PATHS:
        return depths
    if path.endswith("/"):
        # lxml reads a trailing "/" as "/*"
        path += "*"
    in_predicate = False
    for op, tag in _tokens(path):
        if depths is None:
            break
        low, open_ = depths
        if in_predicate:
            in_predicate = op != "]"
        elif op == "[":
            # a predicate only filters the step before it: count it as true
            in_predicate = True
        elif op == "//":
            # the step after it (a tag or "*") selects descendants: one level down or more
            depths = (low, True)
        elif op == "..":
            # the root has no parent: lxml selects nothing above it
            if open_:
                depths = (max(low - 1, 0), True)
            elif low:
                depths = (low - 1, False)
            else:
                depths = None
        elif op == "*" or (not op and tag):
            depths = (low + 1, open_)
    return depths


def selects_root(path: str, within: Optional[str] = None) -> bool:
    """Whether ``path`` (from each element ``within`` selects, when given) can select the tool root.

    The rule follows each step's depth below the tool root: ``.`` keeps it, a tag or ``*`` goes one level down, ``..``
    one level up (lxml selects nothing above the root) and a step after ``//`` one level down or more. The selector
    can select the root when its last step can be at depth 0: ``''``, ``.``, ``./.``, ``inputs/..``,
    ``inputs/param/../..`` and ``.//command/..`` (when the root has a ``command`` child) can; ``inputs/param/..``
    and ``..`` can't. A predicate counts as true, so ``.[1]`` reads as the root, though lxml's position predicates
    never select it. For a selector ``selector_is_valid`` accepts; one that doesn't tokenize reads as not selecting
    the root.
    """
    depths: _Depths = (0, False)
    try:
        if within is not None:
            depths = _step_depths(within, depths)
        depths = _step_depths(path, depths)
    except (SyntaxError, KeyError, ValueError):
        return False
    return depths is not None and depths[0] == 0


def targets_root_identity(path: str) -> bool:
    return bool(_ROOT_IDENTITY_ATTR.search(path))


# What a selector's steps select, besides a tag name: the tool root, any element, or elements that can't be
# dependency elements (below the root's children, and not children of a ``requirements`` element).
_ROOT = "."
_ANY = "*"
_NOT_DEPENDENCIES = "/"


def _below(selected: str) -> str:
    """What a ``*`` step selects below the elements ``selected`` stands for (children or, after ``//``, descendants)."""
    if selected in (_ROOT, _ANY, "requirements"):
        return _ANY
    return _NOT_DEPENDENCIES


def selector_reaches_dependencies(path: str) -> bool:
    """Whether ``path`` can select a ``requirements``, ``requirement`` or ``container`` element (``DEPENDENCY_TAGS``).

    Read from the selector's steps as lxml's ElementPath reads them. A predicate only filters its step, so what it
    tests doesn't count: ``inputs/param[@name='container_type']`` and ``inputs/param[requirement]`` can't select one.
    A step naming one of the three tags counts wherever it is (``requirements/requirement``, ``.//container``). Galaxy
    reads a tool's dependencies from the root's ``requirements`` child and its children, so ``*`` counts where it can
    land there (``*``, ``//*``, ``*/*``, ``requirements/*``, ``./``) and not below another element (``inputs/*``,
    ``inputs//*``). ``..`` selects what the step before the one it undoes selected (``inputs/param/..`` reads as
    ``inputs``); it counts when it undoes a step after ``//`` or goes above the root (``.//param/..``, ``..``). The
    tool root (``.``, ``''``) doesn't count. A selector this can't read counts: one that doesn't tokenize, an
    absolute path (``/inputs``, ``//param``) or ``//.`` (lxml refuses both), or one with a step other than a tag,
    ``*``, ``.`` or ``..``, such as ``node()``.
    """
    if path in ROOT_PATHS:
        return False
    if path.endswith("/"):
        # lxml reads a trailing "/" as "/*"
        path += "*"
    try:
        tokens = _tokens(path)
    except (SyntaxError, KeyError, ValueError):
        return True
    if tokens and tokens[0][0] in ("/", "//"):
        # an absolute path, which lxml refuses on an element
        return True
    # what each step selected, and whether it selected descendants (after "//")
    steps: List[Tuple[str, bool]] = [(_ROOT, False)]
    descendants = False
    depth = 0
    for i, (op, tag) in enumerate(tokens):
        if op == "[":
            depth += 1
        elif op == "]":
            depth -= 1
        elif depth or op == "/":
            # a predicate's contents, or a step separator
            continue
        elif op == "//":
            descendants = True
        elif op == "." and not descendants:
            # the same elements; lxml refuses "//.", which the last branch reads as a selector this can't read
            continue
        elif op == "..":
            if len(steps) == 1 or steps[-1][1]:
                # above the root (lxml selects nothing there), or the parents of descendants: any element
                steps = [(_ANY, False)]
            else:
                steps.pop()
        elif op == "*":
            steps.append((_below(steps[-1][0]), descendants))
            descendants = False
        elif not op and tag and not (i + 1 < len(tokens) and tokens[i + 1][0] in ("(", "()")):
            steps.append((tag, descendants))
            descendants = False
        else:
            return True
    selected = steps[-1][0]
    return selected == _ANY or selected in DEPENDENCY_TAGS


def fragment_touches_dependencies(text: str) -> bool:
    return any(isinstance(e.tag, str) and e.tag in DEPENDENCY_TAGS for e in parse_fragment(text).iter())
