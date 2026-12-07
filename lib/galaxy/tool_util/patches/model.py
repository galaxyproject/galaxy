"""Pydantic models for tool patch files and the runtime patch state."""

import posixpath
import re
from typing import (
    Any,
    Dict,
    get_args,
    List,
    Literal,
    Optional,
    Set,
    Tuple,
    Union,
)

from lxml import etree
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
    StrictBool,
    StrictStr,
)
from typing_extensions import (
    Annotated,
    Self,
)

from .xmlutil import (
    canon_fragment,
    fragment_touches_requirements,
    parse_fragment,
    selector_is_valid,
    selector_mentions_requirements,
    selector_tag,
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
MergeState = Literal["applied", "mismatch"]
PatchStateName = Literal["applied", "already_applied", "mismatch", "skipped", "advisory"]

REPRODUCIBILITY_LEVELS: Tuple[ReproducibilityLevel, ...] = get_args(ReproducibilityLevel)
CHANGE_KINDS: Tuple[ChangeKind, ...] = get_args(ChangeKind)
SECURITY: ChangeKind = "security"
COMPAT: ChangeKind = "compat"
PYTHON2TO3: ChangeKind = "python2to3"
# python2to3 ops rewrite template text only: the command or one named template configfile.
PYTHON2TO3_PATH = r"command|configfiles/configfile\[@name='[^'\[\]]+'\]"
NEEDED_FROM_PATTERN = r"^\d{2}\.\d+$"

Occurrences = Annotated[int, Field(strict=True, gt=0)]
NeededFrom = Annotated[str, Field(strict=True, pattern=NEEDED_FROM_PATTERN)]
Sha256 = Annotated[str, Field(strict=True, pattern=r"^[0-9a-f]{64}$")]
NonEmptyStr = Annotated[str, Field(strict=True, min_length=1)]
GitSha = Annotated[str, Field(strict=True, pattern=r"^[0-9a-f]{7,40}$")]
RepoName = Annotated[str, Field(strict=True, pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")]
PositiveInt = Annotated[int, Field(strict=True, gt=0)]

# Generator proposal (validator-only < sanitizer/command/configfile < everything else).
_STRUCTURAL_TAGS = frozenset({"tool", "inputs", "section", "conditional", "when", "repeat"})
_VALIDATOR_TAGS = frozenset({"validator", "param"})
_UNUSUAL_TAGS = frozenset({"sanitizer", "valid", "mapping", "add", "remove", "command", "configfile", "configfiles"})
_OPS_ONLY_FIELDS = frozenset(
    {
        "reproducibility",
        "reproducibility_doc",
        "reproducibility_reason",
        "changes_requirements",
        "fixes",
        "script_sha256",
    }
)


def level_index(level: ReproducibilityLevel) -> int:
    return REPRODUCIBILITY_LEVELS.index(level)


def _check_selector(path: str, *, element_op: bool) -> None:
    if targets_root_identity(path):
        raise ValueError(f"selector {path!r} targets a root identity attribute")
    if not selector_is_valid(path):
        raise ValueError(f"invalid selector {path!r}")
    if element_op and selects_root(path):
        raise ValueError(f"selector {path!r} targets the tool root")


def _check_fragment(text: str, field: str) -> None:
    try:
        fragment = parse_fragment(text)
    except etree.XMLSyntaxError as e:
        raise ValueError(f"{field} is not an XML fragment: {e}")
    if fragment.tag == "tool":
        raise ValueError(f"{field} may not be a <tool> element")


class _FileModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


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
            side, _, child = self.position.partition(":")
            if side not in ("before", "after") or not child or not selector_is_valid(child) or selects_root(child):
                raise ValueError(f"position must be first, last, before:<path> or after:<path>, not {self.position!r}")
        return self


class RemoveElement(_FileModel):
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


def op_touches_requirements(body: OpBody) -> bool:
    """Static check: fragments hold requirement elements or the selector names them."""
    if selector_mentions_requirements(body.selector):
        return True
    return any(fragment_touches_requirements(f) for f in body.fragments)


def _op_tags(body: OpBody) -> Set[str]:
    tags = {selector_tag(body.selector)} | {str(parse_fragment(f).tag) for f in body.fragments}
    return {t for t in tags if t is not None} - _STRUCTURAL_TAGS


def propose_level(bodies: List[OpBody]) -> ReproducibilityLevel:
    """Lowest level the op targets allow; never identical."""
    unusual = False
    for body in bodies:
        tags = _op_tags(body)
        if op_touches_requirements(body):
            return "ordinary_inputs"
        if "validator" in tags and tags <= _VALIDATOR_TAGS:
            continue
        if tags & _UNUSUAL_TAGS:
            unusual = True
        else:
            return "ordinary_inputs"
    return "unusual_inputs" if unusual else "rejects_inputs"


class UpstreamRef(_FileModel):
    repo: RepoName
    pr: PositiveInt
    merge_commit: GitSha
    kind: Optional[ChangeKind] = None
    subset: Optional[StrictBool] = None
    # the collection's provenance, carried into patch states and not acted on:
    # the state the file reads at merge_commit; None means already_applied
    merge_state: Optional[MergeState] = None
    # with subset: what the patch leaves out of the PR
    dropped: Optional[NonEmptyStr] = None
    # with subset: how the fix differs from upstream's
    variant: Optional[NonEmptyStr] = None


class GalaxyChange(_FileModel):
    repo: RepoName
    pr: Optional[PositiveInt] = None
    commit: Optional[GitSha] = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if (self.pr is None) == (self.commit is None):
            raise ValueError("galaxy_change needs exactly one of pr or commit")
        return self


class Advisory(_FileModel):
    fixed_in: NonEmptyStr
    vulnerable: Vulnerable
    action: FileAdvisoryAction
    code: NonEmptyStr
    reason: NonEmptyStr
    kind: Optional[ChangeKind] = None
    # advisory overrides only: ignored unless it equals the unpatched expanded sha256
    expanded_sha256: Optional[Sha256] = None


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


class PatchFile(_FileModel):
    format_version: Literal[1]
    kind: FileKind
    # the upstream PRs the file follows, for reference; a fix the collection authored, or an advisory no upstream
    # change addresses, has none
    upstream: List[UpstreamRef] = Field(default_factory=list)
    needed_from: Optional[NeededFrom] = None
    galaxy_change: Optional[List[GalaxyChange]] = Field(default=None, min_length=1)
    reproducibility: Optional[ReproducibilityLevel] = None
    reproducibility_doc: Optional[StrictStr] = None
    reproducibility_reason: Optional[StrictStr] = None
    changes_requirements: StrictBool = False
    fixes: Any = None
    # the installed script the ops are written for; a missing or different script makes every unit a mismatch
    script_sha256: Optional[ScriptGuard] = None
    ops: Optional[List[PatchOp]] = Field(default=None, min_length=1)
    advisory: Optional[Advisory] = None
    # the collection's own metadata: any mapping with string keys, its contents unvalidated like fixes; not acted on
    provenance: Optional[Dict[str, Any]] = None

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
        """True when reproducibility and changes_requirements describe ops of this kind.

        In a mixed file they describe the security ops; compat and python2to3 ops are identical. A mixed file
        without security ops is identical throughout.
        """
        if self.kind != "mixed":
            return True
        return kind == SECURITY or not self.ops_of_kind(SECURITY)

    def policy_ops(self) -> List[PatchOp]:
        """Ops that reproducibility and changes_requirements describe."""
        return [op for op in self.ops or [] if self.policy_governs(self.op_kind(op))]

    @model_validator(mode="after")
    def _check_rules(self) -> Self:
        ops = self.ops or []
        if not ops and self.advisory is None:
            raise ValueError("a patch file needs ops, an advisory or both")
        if self.kind == "mixed":
            if any(op.kind is None for op in ops):
                raise ValueError("every op in a mixed file needs kind")
            if any(u.kind is None for u in self.upstream):
                raise ValueError("every upstream entry in a mixed file needs kind")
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
        has_compat = bool(self.ops_of_kind(COMPAT))
        if self.needed_from is not None and not has_compat:
            raise ValueError("needed_from is only for files with compat ops")
        if has_compat != (self.galaxy_change is not None):
            raise ValueError("galaxy_change is required with compat ops and forbidden otherwise")
        if ops:
            self._check_ops_fields()
        else:
            carried = sorted(_OPS_ONLY_FIELDS & self.model_fields_set)
            if carried:
                raise ValueError(f"an advisory-only file can't carry {carried}")
        return self

    def _check_ops_fields(self) -> None:
        if self.reproducibility is None:
            raise ValueError("reproducibility is required with ops")
        if not (self.reproducibility_doc or "").strip():
            raise ValueError("reproducibility_doc is required with ops")
        if self.reproducibility_reason is not None and not self.reproducibility_reason.strip():
            raise ValueError("reproducibility_reason must be non-empty when present")
        if not self.ops_of_kind(SECURITY) and self.reproducibility != "identical":
            what = "a mixed file without security ops" if self.kind == "mixed" else f"{self.kind} ops"
            raise ValueError(f"{what} must be reproducibility: identical")
        if self.kind == "mixed" and any(op_touches_requirements(op.body) for op in self.ops_of_kind(COMPAT)):
            raise ValueError("compat ops in a mixed file can't touch requirements")
        bodies = [op.body for op in self.policy_ops()]
        touches = any(op_touches_requirements(b) for b in bodies)
        if touches != self.changes_requirements:
            raise ValueError(f"changes_requirements must be {touches} for these ops")
        if self.kind == PYTHON2TO3:
            return  # identical by construction (the collection proves it), not by op targets
        proposed = propose_level(bodies)
        if level_index(self.reproducibility) < level_index(proposed) and not self.reproducibility_reason:
            raise ValueError(f"reproducibility below the proposed {proposed!r} needs reproducibility_reason")


class CodeEntry(_FileModel):
    level: AdvisoryLevel
    message: StrictStr
    url: Optional[StrictStr] = None
    actions: List[AdvisoryAction]


class CodesFile(_FileModel):
    format_version: Literal[1]
    codes: Dict[str, CodeEntry]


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


class PatchState(BaseModel):
    state: PatchStateName
    kind: ChangeKind
    key: str
    collection: CollectionRef
    path: str
    digest: str
    upstream: List[UpstreamRef] = Field(default_factory=list)
    reproducibility: Optional[ReproducibilityLevel] = None
    reproducibility_doc: Optional[str] = None
    changes_requirements: bool = False
    advisory: Optional[AdvisoryInfo] = None
    detail: Optional[str] = None
    # later collections with a file for this key, in order, ignored for the tool
    shadowed: List[CollectionRef] = Field(default_factory=list)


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
    requirement_changes: bool = True


class CollectionSummary(BaseModel):
    name: str
    version: str
    digest: str


class ToolPatchCollectionsSummary(BaseModel):
    collections: List[CollectionSummary] = Field(default_factory=list)
    policy: PatchPolicy = Field(default_factory=PatchPolicy)
    galaxy_series: Optional[str] = None
