"""Pydantic models for tool patch files and the runtime patch state.

Galaxy reads strictly what it acts on: the ops, the checks, the file's kind, the fields that gate the ops
(``needed_from``, ``reproducibility``, ``reproducibility_doc``, ``changes_dependencies``, ``script_sha256``), the
advisory and the rules tying them together. The rest of a file, and ``codes.yml``, is metadata: a key this Galaxy
doesn't know is ignored, an unknown value of a metadata enum is read as a fallback that tells the admin no less, and
metadata that fails validation (an ``upstream`` or ``galaxy_change`` entry, a ``reproducibility_reason``,
``provenance``, a ``codes.yml`` entry) is left out. A patch file names all of these in one warning, so a collection
written for a newer Galaxy still loads. Authoring rules live in the collection's own lint.

Values are read with their YAML type: a number is not read as a boolean or a string, nor a boolean or a float as an
integer. An optional key is left out, not given null: an explicit null makes the file invalid, in metadata too, unless
null is the field's documented value (a code's ``url``). So does a null on a required key, and a null entry of a list
or of ``codes.yml``'s ``codes``: each is reported where it is, never left out like a wrongly typed value or entry.

Because Galaxy ignores metadata it doesn't know, a new field that changes whether or how ops apply needs a
``format_version`` bump: older releases would otherwise apply the ops without it.
"""

import posixpath
import re
from typing import (
    Any,
    ClassVar,
    Dict,
    FrozenSet,
    get_args,
    get_origin,
    List,
    Literal,
    Optional,
    Pattern,
    Tuple,
    TypeVar,
    Union,
)

from lxml import etree
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
    PrivateAttr,
    StrictBool,
    StrictStr,
    TypeAdapter,
    ValidationError,
    ValidationInfo,
    ValidatorFunctionWrapHandler,
)
from pydantic_core import PydanticCustomError
from typing_extensions import (
    Annotated,
    Self,
)

from .xmlutil import (
    canon_fragment,
    fragment_has_doctype,
    fragment_has_entity_reference,
    fragment_touches_dependencies,
    invalid_selector_attributes,
    invalid_selector_tags,
    parse_fragment,
    selector_has_brace_outside_quotes,
    selector_has_whitespace_outside_quotes,
    selector_is_valid,
    selector_reaches_dependencies,
    selector_uses_not_equal,
    selects_root,
    targets_root_identity,
)

# In the order the units apply: python2to3 converts the Cheetah code first, so security and compat ops see Python 3.
ChangeKind = Literal["python2to3", "security", "compat"]
FileKind = Literal["python2to3", "security", "compat", "mixed"]
ReproducibilityLevel = Literal["identical", "rejects_inputs", "unusual_inputs", "ordinary_inputs"]
AdvisoryAction = Literal["upgrade", "update_revision", "info", "enable_policy"]
FileAdvisoryAction = Literal["upgrade", "update_revision", "info"]
AdvisoryLevel = Literal["must_fix", "consider", "info"]
Vulnerable = Literal[True, "unknown"]
FormatVersion = Literal[1]
MergeState = Literal["applied", "mismatch"]
PatchStateName = Literal["applied", "already_applied", "mismatch", "skipped", "advisory", "exposed", "shadowed"]
ChecksOutcome = Literal["passed", "failed"]

REPRODUCIBILITY_LEVELS: Tuple[ReproducibilityLevel, ...] = get_args(ReproducibilityLevel)
CHANGE_KINDS: Tuple[ChangeKind, ...] = get_args(ChangeKind)
ADVISORY_ACTIONS: Tuple[AdvisoryAction, ...] = get_args(AdvisoryAction)
FILE_ADVISORY_ACTIONS: Tuple[FileAdvisoryAction, ...] = get_args(FileAdvisoryAction)
ADVISORY_LEVELS: Tuple[AdvisoryLevel, ...] = get_args(AdvisoryLevel)
VULNERABLE_VALUES: Tuple[Vulnerable, ...] = get_args(Vulnerable)
MERGE_STATES: Tuple[MergeState, ...] = get_args(MergeState)
SECURITY: ChangeKind = "security"
COMPAT: ChangeKind = "compat"
PYTHON2TO3: ChangeKind = "python2to3"
# python2to3 ops rewrite template text only: the command or one named template configfile.
PYTHON2TO3_PATH = r"command|configfiles/configfile\[@name='[^'\[\]]+'\]"
NEEDED_FROM_PATTERN = r"^\d{2}\.\d+$"
# an add_element position other than first or last: a side and a child selector that starts with no white space
_POSITION_CHILD = re.compile(r"(before|after):\S.*")


def _exactly(literal: Any) -> BeforeValidator:
    """Validation of ``literal``'s values that compares their types too.

    pydantic reads a literal's values by equality, whatever the strict setting: ``1`` and ``1.0`` as ``True``, and,
    in recent releases, ``True`` and ``1.0`` as ``1``. The error is pydantic's own literal error.
    """
    values = get_args(literal)
    shown = [repr(v) for v in values]
    expected = shown[0] if len(shown) == 1 else f"{', '.join(shown[:-1])} or {shown[-1]}"

    def check(value: Any) -> Any:
        if not any(type(value) is type(v) and value == v for v in values):
            raise PydanticCustomError("literal_error", "Input should be {expected}", {"expected": expected})
        return value

    return BeforeValidator(check)


StrictFormatVersion = Annotated[FormatVersion, _exactly(FormatVersion)]
StrictVulnerable = Annotated[Vulnerable, _exactly(Vulnerable)]
Occurrences = Annotated[int, Field(strict=True, gt=0)]
NeededFrom = Annotated[str, Field(strict=True, pattern=NEEDED_FROM_PATTERN)]
Sha256 = Annotated[str, Field(strict=True, pattern=r"^[0-9a-f]{64}$")]
NonEmptyStr = Annotated[str, Field(strict=True, min_length=1)]
GitSha = Annotated[str, Field(strict=True, pattern=r"^[0-9a-f]{7,40}$")]
RepoName = Annotated[str, Field(strict=True, pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")]
PositiveInt = Annotated[int, Field(strict=True, gt=0)]
# the error type of an explicit null, and its message where Galaxy reads the key as absent
NULL_VALUE = "null_value"
NULL_MESSAGE = "Input is null; leave the key out"
# the message of a null entry of a list or mapping (same error type)
NULL_ENTRY_MESSAGE = "Input is null; leave the entry out"
# the message of a null on a key Galaxy requires (same error type)
NULL_REQUIRED_MESSAGE = "Input is null; give the key a value"

_OPS_ONLY_FIELDS = frozenset(
    {
        "reproducibility",
        "reproducibility_doc",
        "reproducibility_reason",
        "changes_dependencies",
        "fixes",
        "script_sha256",
    }
)


_T = TypeVar("_T")


def _refuse_null_entry(value: Any) -> Any:
    if value is None:
        raise PydanticCustomError(NULL_VALUE, NULL_ENTRY_MESSAGE)
    return value


# An entry of a list or mapping in a collection's file (``List[Entry[UpstreamRef]]``): null fails at the entry's own
# location with ``NULL_ENTRY_MESSAGE``, whatever the entry's type, and isn't left out like a wrongly typed entry.
Entry = Annotated[_T, BeforeValidator(_refuse_null_entry)]


def level_index(level: ReproducibilityLevel) -> int:
    return REPRODUCIBILITY_LEVELS.index(level)


def _check_selector(path: str, *, element_op: bool) -> None:
    if selector_has_whitespace_outside_quotes(path):
        raise ValueError(f"whitespace outside a quoted value in selector {path!r}")
    if selector_has_brace_outside_quotes(path):
        raise ValueError(f"namespaced name outside a quoted value in selector {path!r}")
    if targets_root_identity(path):
        raise ValueError(f"selector {path!r} targets a root identity attribute")
    if not selector_is_valid(path):
        raise ValueError(f"invalid selector {path!r}")
    if selector_uses_not_equal(path):
        raise ValueError(f"'!=' is not supported by lxml's ElementPath (it matches nothing): {path}")
    invalid_tags = invalid_selector_tags(path)
    if invalid_tags:
        raise ValueError(f"invalid tag name {invalid_tags[0]!r} in selector {path!r}")
    invalid_attributes = invalid_selector_attributes(path)
    if invalid_attributes:
        raise ValueError(f"invalid attribute name {invalid_attributes[0]!r} in selector {path!r}")
    if element_op and selects_root(path):
        raise ValueError(f"selector {path!r} targets the tool root")


def _check_fragment(text: str, field: str) -> None:
    try:
        fragment = parse_fragment(text)
    except etree.XMLSyntaxError as e:
        raise ValueError(f"{field} is not an XML fragment: {e}")
    if fragment_has_doctype(fragment):
        raise ValueError(f"{field} may not hold a DOCTYPE or entity declarations")
    if fragment_has_entity_reference(fragment):
        raise ValueError(f"{field} may not hold an entity reference")
    if fragment.tag == "tool":
        raise ValueError(f"{field} may not be a <tool> element")


class FormatModel(BaseModel):
    """A model of a collection's files (patch files, ``codes.yml``, ``collection.yml``).

    An optional key is left out or given a value: an explicit null on a field with a default fails with
    ``NULL_MESSAGE``, unless the field is ``nullable``. A null on a required field fails with
    ``NULL_REQUIRED_MESSAGE``, in metadata too: it isn't left out like a value of the wrong type. The entries of
    list and mapping fields are ``Entry``: a null entry fails with ``NULL_ENTRY_MESSAGE``. A patch file's
    ``provenance`` and ``fixes`` are the exception: their contents aren't validated, nulls included.
    So a plain ``model_dump()``, which writes absent optional fields as null, doesn't validate back: dump with
    ``exclude_none=True`` for the form a file writes.
    """

    # optional fields whose documented values include null
    nullable: ClassVar[FrozenSet[str]] = frozenset()

    @field_validator("*", mode="before")
    @classmethod
    def _refuse_null(cls, value: Any, info: ValidationInfo) -> Any:
        name = info.field_name
        assert name is not None
        if value is None and name not in cls.nullable:
            required = cls.model_fields[name].is_required()
            raise PydanticCustomError(NULL_VALUE, NULL_REQUIRED_MESSAGE if required else NULL_MESSAGE)
        return value


class _FileModel(FormatModel):
    """What Galaxy acts on: a key it doesn't know rejects the file."""

    model_config = ConfigDict(extra="forbid")


class _MetadataModel(FormatModel):
    """Metadata Galaxy doesn't act on: a key it doesn't know is ignored."""

    model_config = ConfigDict(extra="ignore")

    # field -> (the values this Galaxy knows, what any other value of the same type is read as); a list field lists
    # a value read twice once
    fallbacks: ClassVar[Dict[str, Tuple[Tuple[Any, ...], Any]]] = {}

    @classmethod
    def read_leniently(cls, data: Any, where: str, ignored: List[str]) -> Any:
        """``data`` with unknown enum values replaced by their fallback; appends what it ignores to ``ignored``.

        Unknown keys are named (``where`` prefixes them) and left for ``extra="ignore"`` to drop. Values of another
        type are left as they are, so a wrongly typed field still fails validation.
        """
        if not isinstance(data, dict):
            return data
        ignored.extend(f"{where}{key}" for key in data if key not in cls.model_fields)
        data = dict(data)
        for name, (known, fallback) in cls.fallbacks.items():
            if name not in data:
                continue
            value = data[name]
            if get_origin(cls.model_fields[name].annotation) is not list:
                data[name] = _known_value(value, known, fallback, f"{where}{name}", ignored)
            elif isinstance(value, list):
                # every entry keeps its index, so that an entry failing validation fails at its own
                data[name] = [
                    _known_value(item, known, fallback, f"{where}{name}[{i}]", ignored) for i, item in enumerate(value)
                ]
        return data

    @field_validator("*", mode="after")
    @classmethod
    def _list_each_value_once(cls, value: Any, info: ValidationInfo) -> Any:
        # after validation, so that duplicates removed don't shift the index an entry's error is reported at
        if info.field_name not in cls.fallbacks or not isinstance(value, list):
            return value
        values: List[Any] = []
        for item in value:
            if item not in values:
                values.append(item)
        return values


def _known_value(value: Any, known: Tuple[Any, ...], fallback: Any, where: str, ignored: List[str]) -> Any:
    if isinstance(value, tuple({type(k) for k in known})) and value not in known:
        ignored.append(f"{where} {value!r} (read as {fallback!r})")
        return fallback
    return value


class _MetadataFile(_MetadataModel):
    """A whole file read leniently.

    ``ignored`` lists what it holds that this Galaxy doesn't know; ``dropped`` the metadata left out because it
    failed validation.
    """

    # fields whose value is left out, as if absent, when it fails validation
    droppable: ClassVar[FrozenSet[str]] = frozenset()
    # list or mapping fields whose entries are left out one by one when they fail validation (a null entry, or a null
    # in one, fails)
    droppable_entries: ClassVar[FrozenSet[str]] = frozenset()

    _ignored: List[str] = PrivateAttr(default_factory=list)
    _dropped: List[str] = PrivateAttr(default_factory=list)

    @property
    def ignored(self) -> List[str]:
        """Unknown keys as dotted paths, and unknown values with what they were read as."""
        return self._ignored

    @property
    def dropped(self) -> List[str]:
        """Metadata left out because it failed validation, each with why."""
        return self._dropped

    @classmethod
    def _read_nested_leniently(cls, data: Dict[Any, Any], ignored: List[str]) -> None:
        """Read the metadata models nested in ``data`` leniently, replacing them in place."""

    @model_validator(mode="wrap")
    @classmethod
    def _read_leniently_first(cls, data: Any, handler: ValidatorFunctionWrapHandler) -> Any:
        if not isinstance(data, dict):
            return handler(data)
        ignored: List[str] = []
        data = cls.read_leniently(data, "", ignored)
        cls._read_nested_leniently(data, ignored)
        dropped: List[str] = []
        while True:
            try:
                parsed = handler(data)
                break
            except ValidationError as e:
                if not cls._drop_invalid(data, e, dropped):
                    raise
        parsed._ignored = ignored
        parsed._dropped = dropped
        return parsed

    @classmethod
    def _drop_invalid(cls, data: Dict[Any, Any], error: ValidationError, dropped: List[str]) -> bool:
        """Leave out of ``data`` the droppable metadata ``error`` is about; False if it is about anything else, or is
        an explicit null."""
        reasons: Dict[Tuple[Any, ...], List[str]] = {}
        for e in error.errors():
            target = cls._droppable_target(data, e["loc"])
            if target is None or e["type"] == NULL_VALUE:
                return False
            rest = _dotted(e["loc"][len(target) :])
            reasons.setdefault(target, []).append(f"{rest}: {e['msg']}" if rest else e["msg"])
        entries_by_field: Dict[Any, List[Any]] = {}
        for target, why in reasons.items():
            dropped.append(f"{_dotted(target)} dropped ({'; '.join(why)})")
            if len(target) == 1:
                del data[target[0]]
            else:
                entries_by_field.setdefault(target[0], []).append(target[1])
        for field, keys in entries_by_field.items():
            if field not in data:
                continue
            entries = data[field] = data[field].copy()
            # list entries last to first, so the earlier indexes stay valid
            for key in sorted(keys, reverse=True) if isinstance(entries, list) else keys:
                del entries[key]
            if not entries and field in cls.droppable:
                # a field left empty reads as absent
                del data[field]
        return True

    @classmethod
    def _droppable_target(cls, data: Dict[Any, Any], loc: Tuple[Any, ...]) -> Optional[Tuple[Any, ...]]:
        """The droppable field, or entry of one, that an error at ``loc`` is about."""
        if not loc or loc[0] not in data:
            return None
        field = loc[0]
        entries = data[field]
        if field in cls.droppable_entries and len(loc) > 1:
            if isinstance(entries, list) and isinstance(loc[1], int) and 0 <= loc[1] < len(entries):
                return loc[:2]
            if isinstance(entries, dict) and loc[1] in entries:
                return loc[:2]
        return (field,) if field in cls.droppable else None


def _dotted(loc: Tuple[Any, ...]) -> str:
    """``loc`` written as in the file: ``upstream[0].pr``, ``codes.partial_fix.level``."""
    out = ""
    for part in loc:
        if isinstance(part, int):
            out += f"[{part}]"
        else:
            # pydantic names a mapping's key "[key]"
            out += f".{part}" if out and not str(part).startswith("[") else str(part)
    return out


class ReplaceText(_FileModel):
    path: StrictStr
    old: NonEmptyStr
    new: NonEmptyStr
    occurrences: Occurrences

    @property
    def selector(self) -> str:
        return self.path

    @property
    def fragments(self) -> List[str]:
        return []

    @model_validator(mode="after")
    def _check(self) -> Self:
        _check_selector(self.path, element_op=False)
        if self.old == self.new:
            raise ValueError("old and new are equal")
        return self


class ReplaceElement(_FileModel):
    path: StrictStr
    old: NonEmptyStr
    new: NonEmptyStr
    occurrences: Occurrences

    @property
    def selector(self) -> str:
        return self.path

    @property
    def fragments(self) -> List[str]:
        return [self.old, self.new]

    @model_validator(mode="after")
    def _check(self) -> Self:
        _check_selector(self.path, element_op=True)
        _check_fragment(self.old, "old")
        _check_fragment(self.new, "new")
        if canon_fragment(self.old) == canon_fragment(self.new):
            raise ValueError("old and new are equal")
        return self


class AddElement(_FileModel):
    parent: StrictStr
    new: NonEmptyStr
    position: StrictStr = "last"
    occurrences: Occurrences

    @property
    def selector(self) -> str:
        return self.parent

    @property
    def fragments(self) -> List[str]:
        return [self.new]

    @model_validator(mode="after")
    def _check(self) -> Self:
        _check_selector(self.parent, element_op=False)
        _check_fragment(self.new, "new")
        if self.position not in ("first", "last"):
            not_a_position = f"position must be first, last, before:<path> or after:<path>, not {self.position!r}"
            if not _POSITION_CHILD.fullmatch(self.position):
                raise ValueError(not_a_position)
            child = self.position.partition(":")[2]
            # the child is a selector like any other (with its messages), and the tool root has no siblings
            _check_selector(child, element_op=False)
            if selects_root(child):
                raise ValueError(not_a_position)
        return self


class RemoveElement(_FileModel):
    """Removes the ``occurrences`` elements ``path`` selects that equal ``old``.

    ``path`` must select only the elements to remove. The op reads as applied only when ``path`` selects nothing, as
    still to apply when exactly ``occurrences`` of what it selects equal ``old``, and as a mismatch for any other
    selection, such as an edited copy of ``old`` in its place. A ``path`` that also selects another element (a sibling
    a broader path finds) can read as still to apply, but that element is still there once the op applied, so the op is
    not idempotent and its unit is a mismatch. A ``path`` that selects nothing reads as applied even when it never
    matched the tool.
    """

    path: StrictStr
    old: NonEmptyStr
    occurrences: Occurrences

    @property
    def selector(self) -> str:
        return self.path

    @property
    def fragments(self) -> List[str]:
        return [self.old]

    @model_validator(mode="after")
    def _check(self) -> Self:
        _check_selector(self.path, element_op=True)
        _check_fragment(self.old, "old")
        return self


OpBody = Union[ReplaceText, ReplaceElement, AddElement, RemoveElement]


class PatchOp(_FileModel):
    replace_text: Optional[ReplaceText] = None
    replace_element: Optional[ReplaceElement] = None
    add_element: Optional[AddElement] = None
    remove_element: Optional[RemoveElement] = None
    kind: Optional[ChangeKind] = None
    needed_from: Optional[NeededFrom] = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        bodies = [b for b in (self.replace_text, self.replace_element, self.add_element, self.remove_element) if b]
        if len(bodies) != 1:
            raise ValueError("an op needs exactly one of replace_text, replace_element, add_element, remove_element")
        return self

    @property
    def body(self) -> OpBody:
        body = self.replace_text or self.replace_element or self.add_element or self.remove_element
        assert body is not None
        return body


def op_touches_dependencies(body: OpBody) -> bool:
    """Static check: the op's fragments hold a dependency element, or its selector can select one
    (:func:`selector_reaches_dependencies`)."""
    if selector_reaches_dependencies(body.selector):
        return True
    return any(fragment_touches_dependencies(f) for f in body.fragments)


class UpstreamRef(_MetadataModel):
    repo: RepoName
    pr: PositiveInt
    merge_commit: GitSha
    kind: Optional[ChangeKind] = None
    subset: Optional[StrictBool] = None
    # the collection's provenance, carried into patch states and not acted on:
    # the state the file reads at merge_commit; absent means already_applied
    merge_state: Optional[MergeState] = None
    # with subset: what the patch leaves out of the PR
    dropped: Optional[NonEmptyStr] = None
    # with subset: how the fix differs from upstream's
    variant: Optional[NonEmptyStr] = None

    # An unknown merge state reads as mismatch, the state that asks for scrutiny: none would claim already_applied.
    fallbacks = {"merge_state": (MERGE_STATES, "mismatch")}


class GalaxyChange(_MetadataModel):
    repo: RepoName
    pr: Optional[PositiveInt] = None
    commit: Optional[GitSha] = None


class Advisory(_MetadataModel):
    fixed_in: NonEmptyStr
    vulnerable: StrictVulnerable
    action: FileAdvisoryAction
    code: NonEmptyStr
    reason: NonEmptyStr
    kind: Optional[ChangeKind] = None
    # advisory overrides only: ignored unless it equals the unpatched expanded sha256
    expanded_sha256: Optional[Sha256] = None

    # Neither is acted on; both are shown to admins. An unknown action reads as info, and an unknown vulnerable
    # (false included) as unknown, never as not vulnerable.
    fallbacks = {
        "action": (FILE_ADVISORY_ACTIONS, "info"),
        "vulnerable": (VULNERABLE_VALUES, "unknown"),
    }


class ScriptGuard(_FileModel):
    """sha256 of a script installed in the tool directory, which the file's ops are written for. Read only."""

    path: StrictStr
    sha256: Sha256

    @field_validator("path")
    @classmethod
    def _check_path(cls, path: str) -> str:
        if (
            not path
            or "\\" in path
            or "\0" in path
            or path.startswith("/")
            or posixpath.normpath(path) != path
            or path == "."
            or path.split("/")[0] == ".."
        ):
            raise ValueError("script_sha256 path must be a normalised path relative to the tool directory")
        return path


def _check_check_path(path: str) -> None:
    if not path:
        raise ValueError("path must be non-empty (an ops selector such as command)")
    _check_selector(path, element_op=False)


def _check_pattern_path(path: str, within: Optional[str] = None) -> None:
    """A check searches each selected element's own text, and the tool root's is only the white space before its
    first child: a pattern needs an element below it. Under ``within``, ``path`` starts from each within element:
    ``.`` reads that element's text, and ``..`` under ``inputs`` the root's."""
    if selects_root(path, within):
        on = repr(path) if within is None else f"{path!r} within {within!r}"
        raise ValueError(f"a pattern needs a path below the tool root, not {on}")


def _compile_pattern(pattern: str) -> Pattern[str]:
    try:
        return re.compile(pattern)
    except (re.error, OverflowError, RecursionError) as e:
        raise ValueError(f"pattern {pattern!r} doesn't compile: {e}")


class AbsentCheck(_FileModel):
    """Fails when an element ``path`` selects has text in which ``pattern`` is found (without one, when ``path``
    selects any element). ``path`` isn't '', and with a pattern it doesn't select the tool root."""

    path: StrictStr
    pattern: Optional[NonEmptyStr] = None
    reason: NonEmptyStr

    _compiled: Optional[Pattern[str]] = PrivateAttr(default=None)

    @property
    def compiled(self) -> Optional[Pattern[str]]:
        """``pattern``, compiled once when the file is validated; None without one."""
        return self._compiled

    @model_validator(mode="after")
    def _check(self) -> Self:
        _check_check_path(self.path)
        if self.pattern is not None:
            _check_pattern_path(self.path)
            self._compiled = _compile_pattern(self.pattern)
        return self


class PresentCheck(_FileModel):
    """Passes when an element ``path`` selects has text in which ``pattern`` is found (without one, any element).

    With ``within``, ``path`` is relative to each element ``within`` selects, and each of them needs such a match.
    ``path`` isn't '', and with a pattern it doesn't select the tool root (``.`` under a ``within`` that selects
    elements below the root reads those elements).
    """

    within: Optional[NonEmptyStr] = None
    path: StrictStr
    pattern: Optional[NonEmptyStr] = None
    reason: NonEmptyStr

    _compiled: Optional[Pattern[str]] = PrivateAttr(default=None)

    @property
    def compiled(self) -> Optional[Pattern[str]]:
        """``pattern``, compiled once when the file is validated; None without one."""
        return self._compiled

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.within is not None:
            _check_selector(self.within, element_op=False)
        _check_check_path(self.path)
        if self.pattern is not None:
            _check_pattern_path(self.path, self.within)
            self._compiled = _compile_pattern(self.pattern)
        return self


CheckBody = Union[AbsentCheck, PresentCheck]


class PatchCheck(_FileModel):
    absent: Optional[AbsentCheck] = None
    present: Optional[PresentCheck] = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if (self.absent is None) == (self.present is None):
            raise ValueError("a check needs exactly one of absent, present")
        return self

    @property
    def body(self) -> CheckBody:
        body = self.absent or self.present
        assert body is not None
        return body


class PatchFile(_MetadataFile):
    format_version: StrictFormatVersion
    kind: FileKind
    # the upstream PRs the file follows, for reference; a fix the collection authored, or an advisory no upstream
    # change addresses, has none
    upstream: List[Entry[UpstreamRef]] = Field(default_factory=list)
    needed_from: Optional[NeededFrom] = None
    galaxy_change: Optional[List[Entry[GalaxyChange]]] = Field(default=None, min_length=1)
    reproducibility: Optional[ReproducibilityLevel] = None
    reproducibility_doc: Optional[StrictStr] = None
    reproducibility_reason: Optional[StrictStr] = None
    changes_dependencies: StrictBool = False
    fixes: Any = None
    # the installed script the ops are written for; a missing or different script makes every unit a mismatch
    script_sha256: Optional[ScriptGuard] = None
    ops: Optional[List[Entry[PatchOp]]] = Field(default=None, min_length=1)
    # what must be absent from, or present in, the loaded tool; a security file with ops or a mixed file with
    # security ops only
    checks: Optional[List[Entry[PatchCheck]]] = Field(default=None, min_length=1)
    advisory: Optional[Advisory] = None
    # the collection's own metadata: any mapping with string keys, its contents unvalidated like fixes; not acted on
    provenance: Optional[Dict[str, Any]] = None

    # Metadata Galaxy doesn't act on: a value that fails validation is left out, upstream and galaxy_change entries
    # one by one. What gates the ops, and the advisory admins are shown, stays strict.
    droppable = frozenset({"upstream", "galaxy_change", "reproducibility_reason", "provenance"})
    droppable_entries = frozenset({"upstream", "galaxy_change"})

    @classmethod
    def _read_nested_leniently(cls, data: Dict[Any, Any], ignored: List[str]) -> None:
        if isinstance(data.get("upstream"), list):
            data["upstream"] = [
                UpstreamRef.read_leniently(u, f"upstream[{i}].", ignored) for i, u in enumerate(data["upstream"])
            ]
        if isinstance(data.get("galaxy_change"), list):
            data["galaxy_change"] = [
                GalaxyChange.read_leniently(g, f"galaxy_change[{i}].", ignored)
                for i, g in enumerate(data["galaxy_change"])
            ]
        if "advisory" in data:
            data["advisory"] = Advisory.read_leniently(data["advisory"], "advisory.", ignored)

    def _default_kind(self) -> Optional[ChangeKind]:
        return None if self.kind == "mixed" else self.kind

    def op_kind(self, op: PatchOp) -> ChangeKind:
        kind = op.kind or self._default_kind()
        assert kind is not None
        return kind

    def op_needed_from(self, op: PatchOp) -> Optional[str]:
        if self.op_kind(op) != COMPAT:
            return None
        return op.needed_from or self.needed_from

    def upstream_kind(self, upstream: UpstreamRef) -> Optional[ChangeKind]:
        return upstream.kind or self._default_kind()

    @property
    def advisory_kind(self) -> Optional[ChangeKind]:
        if self.advisory is None:
            return None
        return self.advisory.kind or self._default_kind()

    def ops_of_kind(self, kind: ChangeKind) -> List[PatchOp]:
        return [op for op in self.ops or [] if self.op_kind(op) == kind]

    def policy_governs(self, kind: ChangeKind) -> bool:
        """True when reproducibility and changes_dependencies describe ops of this kind.

        In a mixed file they describe the security ops; compat and python2to3 ops are identical. A mixed file
        without security ops is identical throughout.
        """
        if self.kind != "mixed":
            return True
        return kind == SECURITY or not self.ops_of_kind(SECURITY)

    def policy_ops(self) -> List[PatchOp]:
        """Ops that reproducibility and changes_dependencies describe."""
        return [op for op in self.ops or [] if self.policy_governs(self.op_kind(op))]

    @model_validator(mode="after")
    def _check_rules(self) -> Self:
        ops = self.ops or []
        if not ops and self.advisory is None:
            raise ValueError("a patch file needs ops, an advisory or both")
        if self.kind == "mixed":
            if any(op.kind is None for op in ops):
                raise ValueError("every op in a mixed file needs kind")
            if self.advisory is not None and self.advisory.kind is None:
                raise ValueError("the advisory in a mixed file needs kind")
            if len({self.op_kind(op) for op in ops}) < 2:
                raise ValueError("a mixed file needs ops of at least two kinds")
        elif any(op.kind not in (None, self.kind) for op in ops):
            raise ValueError(f"op kind must equal the file kind {self.kind!r}")
        for i, op in enumerate(ops):
            if self.op_kind(op) != COMPAT and op.needed_from is not None:
                raise ValueError(f"op {i}: only compat ops have needed_from")
            if self.op_kind(op) == COMPAT and self.op_needed_from(op) is None:
                raise ValueError(f"op {i}: compat ops need needed_from (on the op or the file)")
            if self.op_kind(op) == PYTHON2TO3:
                body = op.body
                if not isinstance(body, ReplaceText) or not re.fullmatch(PYTHON2TO3_PATH, body.path):
                    raise ValueError(
                        f"op {i}: python2to3 ops are replace_text on command or configfiles/configfile[@name='...']"
                    )
        if self.checks is not None and not self.ops_of_kind(SECURITY):
            raise ValueError(
                "checks are only for a security file with ops or a mixed file with security ops,"
                f" not {self._checkless_kind()}"
            )
        has_compat = bool(self.ops_of_kind(COMPAT))
        if self.needed_from is not None and not has_compat:
            raise ValueError("needed_from is only for files with compat ops")
        if ops:
            self._check_ops_fields()
        else:
            carried = sorted(_OPS_ONLY_FIELDS & self.model_fields_set)
            if carried:
                raise ValueError(f"an advisory-only file can't carry {carried}")
        return self

    def _checkless_kind(self) -> str:
        if self.kind == SECURITY:
            return "a security file without ops"
        if self.kind == "mixed":
            return "a mixed file without security ops"
        return f"a {self.kind} file"

    def _check_ops_fields(self) -> None:
        if self.reproducibility is None:
            raise ValueError("reproducibility is required with ops")
        if not (self.reproducibility_doc or "").strip():
            raise ValueError("reproducibility_doc is required with ops")
        if not self.ops_of_kind(SECURITY) and self.reproducibility != "identical":
            what = "a mixed file without security ops" if self.kind == "mixed" else f"{self.kind} ops"
            raise ValueError(f"{what} must be reproducibility: identical")
        if self.kind == "mixed" and any(op_touches_dependencies(op.body) for op in self.ops_of_kind(COMPAT)):
            raise ValueError("compat ops in a mixed file can't touch dependencies")
        touches = any(op_touches_dependencies(op.body) for op in self.policy_ops())
        if touches != self.changes_dependencies:
            raise ValueError(f"changes_dependencies must be {touches} for these ops")


_SHA256: TypeAdapter[str] = TypeAdapter(Sha256)
_CHECK_LIST: TypeAdapter[List[PatchCheck]] = TypeAdapter(Annotated[List[Entry[PatchCheck]], Field(min_length=1)])


def is_sha256(value: Any) -> bool:
    try:
        _SHA256.validate_python(value)
    except ValidationError:
        return False
    return True


def standalone_checks(data: Any) -> Optional[List[PatchCheck]]:
    """The checks of a patch file that fails to load, read on their own; None when they don't validate.

    Only a file whose raw kind and ops allow checks has them: a security file with ops, or a mixed file with an op
    of kind security.
    """
    if not isinstance(data, dict) or data.get("checks") is None:
        return None
    ops = data.get("ops")
    if not isinstance(ops, list) or not ops:
        return None
    if data.get("kind") == "mixed":
        allowed = any(isinstance(op, dict) and op.get("kind") == SECURITY for op in ops)
    else:
        allowed = data.get("kind") == SECURITY
    if not allowed:
        return None
    try:
        return _CHECK_LIST.validate_python(data["checks"])
    except ValidationError:
        return None


class CodeEntry(_MetadataModel):
    level: AdvisoryLevel
    message: StrictStr
    # a code without a link says url: null (the collection's lint asks for the key)
    url: Optional[StrictStr] = None
    actions: List[Entry[AdvisoryAction]]

    nullable = frozenset({"url"})

    # An unknown level reads as must_fix, the most urgent; an unknown action as info. Galaxy acts on neither.
    fallbacks = {
        "level": (ADVISORY_LEVELS, "must_fix"),
        "actions": (ADVISORY_ACTIONS, "info"),
    }


class CodesFile(_MetadataFile):
    format_version: StrictFormatVersion
    codes: Dict[str, Entry[CodeEntry]]

    # a code with a wrongly typed value is left out, so its advisories show without a level or message; a null on a
    # required key of any code, like any other error in codes.yml, makes the whole file unusable, so the patches load
    # without codes
    droppable_entries = frozenset({"codes"})

    @classmethod
    def _read_nested_leniently(cls, data: Dict[Any, Any], ignored: List[str]) -> None:
        if isinstance(data.get("codes"), dict):
            data["codes"] = {
                name: CodeEntry.read_leniently(entry, f"codes.{name}.", ignored)
                for name, entry in data["codes"].items()
            }


# --- runtime state (serialized onto index entries and tools) ---


class CollectionRef(BaseModel):
    name: str
    version: str


class AdvisoryInfo(BaseModel):
    code: str
    level: Optional[AdvisoryLevel] = None
    action: AdvisoryAction
    fixed_in: Optional[str] = None
    vulnerable: Optional[Vulnerable] = None
    reason: Optional[str] = None
    message: Optional[str] = None


class UpstreamInfo(BaseModel):
    """An upstream entry of the file a patch state comes from (``UpstreamRef``), with the values the file gives.

    The state's own model, as ``AdvisoryInfo`` is the advisory's: the patch file's rules (strict types, no explicit
    null) don't apply, so a dump of a state, which writes absent values as null, validates back.
    """

    repo: str
    pr: int
    merge_commit: str
    kind: Optional[ChangeKind] = None
    subset: Optional[bool] = None
    merge_state: Optional[MergeState] = None
    dropped: Optional[str] = None
    variant: Optional[str] = None


class PatchState(BaseModel):
    state: PatchStateName
    kind: ChangeKind
    key: str
    collection: CollectionRef
    path: str
    digest: str
    upstream: List[UpstreamInfo] = Field(default_factory=list)
    reproducibility: Optional[ReproducibilityLevel] = None
    reproducibility_doc: Optional[str] = None
    changes_dependencies: bool = False
    advisory: Optional[AdvisoryInfo] = None
    detail: Optional[str] = None
    # later collections with a file for this key, in order, ignored for the tool
    shadowed: List[CollectionRef] = Field(default_factory=list)
    # the outcome on the loaded tool of the checks of the file this state comes from; None when it has none
    checks: Optional[ChecksOutcome] = None
    # the failing checks' reasons, in file order
    failed_checks: List[str] = Field(default_factory=list)


class ToolPatchInfo(BaseModel):
    # the patch key the tool loaded under; a cache checks its digest again with it
    key: Optional[Tuple[str, ...]] = None
    digest: Optional[str] = None
    states: List[PatchState] = Field(default_factory=list)


def patches_as_dicts(patch: Optional[ToolPatchInfo]) -> Optional[List[Dict[str, Any]]]:
    """API form of a tool's patch states, or None for an unpatched tool."""
    if patch is None or not patch.states:
        return None
    return [state.model_dump(mode="json") for state in patch.states]


class PatchPolicy(BaseModel):
    model_config = ConfigDict(frozen=True)

    reproducibility: ReproducibilityLevel = "ordinary_inputs"
    dependency_changes: bool = True


class CollectionSummary(BaseModel):
    name: str
    version: str
    digest: str


class ToolPatchCollectionsSummary(BaseModel):
    collections: List[CollectionSummary] = Field(default_factory=list)
    policy: PatchPolicy = Field(default_factory=PatchPolicy)
    galaxy_series: Optional[str] = None
