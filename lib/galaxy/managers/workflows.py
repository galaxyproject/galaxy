import copy
import hashlib
import json
import logging
import os
import re
import uuid
from collections.abc import (
    Callable,
    Collection,
)
from typing import (
    Annotated,
    Any,
    cast,
    NamedTuple,
    TYPE_CHECKING,
    TypeAlias,
)

import yaml
from gxformat2 import (
    from_galaxy_native,
    ImportOptions,
    python_to_workflow,
)
from gxformat2.abstract import from_dict
from gxformat2.cytoscape import to_cytoscape
from gxformat2.yaml import ordered_dump
from pydantic import (
    BaseModel,
    Field,
    SerializerFunctionWrapHandler,
    TypeAdapter,
    ValidationError,
    WrapSerializer,
)
from sqlalchemy import (
    and_,
    delete,
    desc,
    false,
    func,
    or_,
    select,
    true,
)
from sqlalchemy.orm import (
    joinedload,
    scoped_session,
    selectinload,
    subqueryload,
)

from galaxy import (
    exceptions,
    model,
    util,
)
from galaxy.files.uris import (
    stream_url_to_str,
    validate_uri_access,
)
from galaxy.job_execution.actions.post import ActionBox
from galaxy.managers import (
    deletable,
    sharable,
)
from galaxy.managers.base import (
    apply_sort_column,
    decode_id,
    security_check,
    sort_expression,
)
from galaxy.managers.context import (
    ProvidesAppContext,
    ProvidesHistoryContext,
    ProvidesUserContext,
)
from galaxy.managers.deferred_commits import (
    commit_unless_deferred,
    deferred_commits,
    rollback,
)
from galaxy.managers.executables import artifact_class
from galaxy.managers.markdown_parse import validate_galaxy_markdown_fence_types
from galaxy.managers.tools import DynamicToolManager
from galaxy.model import (
    History,
    StoredWorkflow,
    StoredWorkflowAnnotationAssociation,
    StoredWorkflowTagAssociation,
    StoredWorkflowUserShareAssociation,
    to_json,
    User,
    Workflow,
    WorkflowInvocation,
    WorkflowInvocationStep,
    WorkflowInvocationToSubworkflowInvocationAssociation,
)
from galaxy.model.base import ensure_object_added_to_session
from galaxy.model.index_filter_util import (
    owner_annotation_exists_filter,
    raw_text_column_filter,
    tag_exists_filter,
    text_column_filter,
    user_exists_filter,
    user_in_filter,
)
from galaxy.model.item_attrs import UsesAnnotations
from galaxy.schema.invocation import InvocationCancellationUserRequest
from galaxy.schema.schema import (
    BasedOnWork,
    CuratedWorkflowsQueryPayload,
    WorkflowIndexQueryPayload,
)
from galaxy.schema.workflows import (
    SubworkflowStoredVersion,
    SubworkflowTrsVersion,
    SubworkflowVersionsResponse,
)
from galaxy.structured_app import MinimalManagerApp
from galaxy.tool_util_models.dynamic_tool_models import DynamicUnprivilegedToolCreatePayload
from galaxy.tools.parameters import (
    params_to_incoming,
    visit_input_values,
)
from galaxy.tools.parameters.basic import (
    DataCollectionToolParameter,
    DataToolParameter,
)
from galaxy.tools.parameters.workflow_utils import (
    ConnectedValue,
    RuntimeValue,
    workflow_building_modes,
)
from galaxy.util.hash_util import md5_hash_str
from galaxy.util.json import (
    safe_dumps,
    safe_loads,
)
from galaxy.util.sanitize_html import sanitize_html
from galaxy.util.search import (
    filter_terms,
    FilteredTerm,
    parse_filters_structured,
    RawTextTerm,
)
from galaxy.work.context import (
    proxy_work_context_for_history,
    WorkRequestContext,
)
from galaxy.workflow.curated import parse_curated_search
from galaxy.workflow.loop import (
    check_loops_enabled,
    parse_loop,
    validate_workflow_loops,
)
from galaxy.workflow.modules import (
    ConnectedInputName,
    InputParameterModule,
    module_factory,
    PickValueModule,
    SubWorkflowModule,
    ToolModule,
    workflow_step_name,
    WorkflowModule,
    WorkflowModuleInjector,
)
from galaxy.workflow.refactor.execute import WorkflowRefactorExecutor
from galaxy.workflow.refactor.schema import (
    RefactorActionExecution,
    RefactorActions,
    StepReferenceByOrderIndex,
    UpgradeSubworkflowAction,
)
from galaxy.workflow.render import (
    STANDALONE_SVG_TEMPLATE,
    WorkflowCanvas,
)
from galaxy.workflow.reports import generate_report
from galaxy.workflow.resources import get_resource_mapper_function
from galaxy.workflow.steps import (
    attach_ordered_steps,
    has_cycles,
)
from galaxy.workflow.trs_proxy import (
    trs_upgrade_version_id,
    trs_version_id,
    TrsProxy,
    TrsServer,
)

if TYPE_CHECKING:
    from sqlalchemy.engine import ScalarResult

log = logging.getLogger(__name__)

MAX_SUBWORKFLOW_URL_DEPTH = 10
GITHUB_FILE_URL_REGEX = re.compile(r"https://(?:www\.)?github\.com/(?P<repo>[^/]+/[^/]+)/(?:blob|raw)/(?P<path>[^?#]+)")
BASED_ON_ADAPTER = TypeAdapter(list[BasedOnWork])

INDEX_SEARCH_FILTERS = {
    "name": "name",
    "tag": "tag",
    "n": "name",
    "t": "tag",
    "user": "user",
    "u": "user",
    "is": "is",
}

INVOCATION_INDEX_SEARCH_FILTERS = {
    "workflow": "workflow",
    "workflow_id": "workflow_id",
    "history": "history",
    "history_id": "history_id",
}


def github_raw_file_url(url: str) -> str:
    """The URL serving the file itself for a link to a file page on github.com, other URLs as they are."""
    if match := GITHUB_FILE_URL_REGEX.match(url):
        return f"https://raw.githubusercontent.com/{match['repo']}/{match['path']}"
    return url


def _tool_steps(workflow: model.Workflow) -> list[model.WorkflowStep]:
    steps = []
    for step in workflow.steps:
        if step.type == "tool":
            steps.append(step)
        elif step.type == "subworkflow" and step.subworkflow:
            steps.extend(_tool_steps(step.subworkflow))
    return steps


class WorkflowsManager(sharable.SharableModelManager[model.StoredWorkflow], deletable.DeletableManagerMixin):
    """Handle CRUD type operations related to workflows. More interesting
    stuff regarding workflow execution, step sorting, etc... can be found in
    the galaxy.workflow module.
    """

    model_class = model.StoredWorkflow
    foreign_key_name = "stored_workflow"
    user_share_model = model.StoredWorkflowUserShareAssociation

    def __init__(self, app: MinimalManagerApp, dynamic_tool_manager: DynamicToolManager):
        super().__init__(app)
        self.app = app
        self.dynamic_tool_manager = dynamic_tool_manager

    def unshare_with_recipient(
        self, item: StoredWorkflow, user: model.User
    ) -> model.StoredWorkflowUserShareAssociation:
        """Delete the recipient's own share along with their tool panel bookmark of the workflow."""
        user_share_assoc = super().unshare_with(item, user, flush=False)
        self.session().execute(
            delete(model.StoredWorkflowMenuEntry).where(
                model.StoredWorkflowMenuEntry.stored_workflow_id == item.id,
                model.StoredWorkflowMenuEntry.user_id == user.id,
            )
        )
        self.session().commit()
        return user_share_assoc

    def copy_workflow_for_user(self, user: model.User, workflow: model.Workflow) -> model.Workflow:
        """Copy ``workflow`` for ``user``, with private copies of the user-defined tools they don't own."""
        # Created before copying, so a user who may not create user-defined tools
        # gets an error instead of a workflow they cannot run.
        tool_copies: dict[int, model.DynamicTool] = {}
        for step in _tool_steps(workflow):
            dynamic_tool = step.dynamic_tool
            if dynamic_tool is None or dynamic_tool.public or dynamic_tool.id in tool_copies:
                continue
            if dynamic_tool.uuid is None or self.dynamic_tool_manager.get_unprivileged_tool_by_uuid(
                user, dynamic_tool.uuid
            ):
                continue
            tool_copies[dynamic_tool.id] = self.dynamic_tool_manager.create_unprivileged_tool(
                user, DynamicUnprivilegedToolCreatePayload(representation=dynamic_tool.value)
            )
        copied_workflow = workflow.copy(user=user)
        for step in _tool_steps(copied_workflow):
            if step.dynamic_tool is not None and step.dynamic_tool.id in tool_copies:
                step.dynamic_tool = tool_copies[step.dynamic_tool.id]
        return copied_workflow

    def ensure_owns_user_defined_tools(self, user: model.User | None, workflow: model.Workflow) -> None:
        """Refuse to run ``workflow`` for a user who doesn't own the user-defined tools it uses."""
        unowned_tool_ids: list[str] = []
        for step in _tool_steps(workflow):
            dynamic_tool = step.user_defined_tool
            if dynamic_tool is None or dynamic_tool.uuid is None:
                continue
            self.dynamic_tool_manager.ensure_can_use_unprivileged_tool(user)
            assert user
            tool_id = dynamic_tool.tool_id or str(dynamic_tool.uuid)
            if (
                not self.dynamic_tool_manager.get_unprivileged_tool_by_uuid(user, dynamic_tool.uuid)
                and tool_id not in unowned_tool_ids
            ):
                unowned_tool_ids.append(tool_id)
        if unowned_tool_ids:
            raise exceptions.ItemAccessibilityException(
                f"This workflow uses user-defined tools owned by another user ({', '.join(unowned_tool_ids)}). "
                "Import the workflow to run it with your own copy of these tools."
            )

    def index_query(
        self, trans: ProvidesUserContext, payload: WorkflowIndexQueryPayload, include_total_count: bool = False
    ) -> tuple["ScalarResult[model.StoredWorkflow]", int | None]:
        show_published = payload.show_published
        show_hidden = payload.show_hidden
        show_deleted = payload.show_deleted
        show_shared = payload.show_shared

        if show_shared is None:
            show_shared = not show_hidden and not show_deleted

        if show_shared and show_deleted:
            message = "show_shared and show_deleted cannot both be specified as true"
            raise exceptions.RequestParameterInvalidException(message)
        if show_shared and show_hidden:
            message = "show_shared and show_hidden cannot both be specified as true"
            raise exceptions.RequestParameterInvalidException(message)

        filters = [
            StoredWorkflow.user == trans.user,
        ]
        user = trans.user
        if user and show_shared:
            filters.append(StoredWorkflowUserShareAssociation.user == user)

        if show_published or user is None and show_published is None:
            filters.append(StoredWorkflow.published == true())

        stmt = select(StoredWorkflow)

        # Do not include workflows authored by deleted users
        if show_published or show_shared:
            stmt = stmt.join(StoredWorkflow.user).where(User.deleted == false())

        if show_shared:
            stmt = stmt.outerjoin(StoredWorkflow.users_shared_with)
        stmt = stmt.outerjoin(StoredWorkflow.tags)

        latest_workflow_load = joinedload(StoredWorkflow.latest_workflow)
        if not payload.skip_step_counts:
            latest_workflow_load = latest_workflow_load.undefer(Workflow.step_count)  # type: ignore[arg-type]
        latest_workflow_load = latest_workflow_load.lazyload(Workflow.steps)

        stmt = stmt.options(joinedload(StoredWorkflow.annotations))
        stmt = stmt.options(latest_workflow_load)
        stmt = stmt.where(or_(*filters))
        stmt = stmt.where(StoredWorkflow.hidden == (true() if show_hidden else false()))
        if payload.search:
            search_query = payload.search
            parsed_search = filter_terms(parse_filters_structured(search_query, INDEX_SEARCH_FILTERS))

            def w_tag_exists(term_text: str, quoted: bool):
                return tag_exists_filter(
                    StoredWorkflowTagAssociation,
                    StoredWorkflowTagAssociation.stored_workflow_id,
                    StoredWorkflow.id,
                    term_text,
                    quoted,
                )

            def name_filter(term):
                return text_column_filter(StoredWorkflow.name, term)

            for term in parsed_search.terms:
                if isinstance(term, FilteredTerm):
                    key = term.filter
                    q = term.text
                    if key == "tag":
                        stmt = stmt.where(w_tag_exists(term.text, term.quoted))
                    elif key == "name":
                        stmt = stmt.where(name_filter(term))
                    elif key == "user":
                        stmt = stmt.where(user_exists_filter(StoredWorkflow.user_id, term.text))
                    elif key == "is":
                        if q == "published":
                            stmt = stmt.where(StoredWorkflow.published == true())
                        elif q == "importable":
                            stmt = stmt.where(StoredWorkflow.importable == true())
                        elif q == "deleted":
                            stmt = stmt.where(StoredWorkflow.deleted == true())
                            show_deleted = True
                        elif q == "shared_with_me":
                            if not show_shared:
                                message = "Can only use tag is:shared_with_me if show_shared parameter also true."
                                raise exceptions.RequestParameterInvalidException(message)
                            if user is None:
                                raise exceptions.RequestParameterInvalidException(
                                    "Can only use search filter is:shared_with_me when logged in."
                                )
                            stmt = stmt.where(StoredWorkflowUserShareAssociation.user == user)
                        elif q == "bookmarked":
                            if user is None:
                                raise exceptions.RequestParameterInvalidException(
                                    "Can only use search filter is:bookmarked when logged in."
                                )
                            stmt = stmt.join(
                                model.StoredWorkflowMenuEntry,
                                model.StoredWorkflowMenuEntry.stored_workflow_id == StoredWorkflow.id,
                            ).where(model.StoredWorkflowMenuEntry.user_id == user.id)
                elif isinstance(term, RawTextTerm):
                    stmt = stmt.where(
                        raw_text_column_filter(
                            [
                                StoredWorkflow.name,
                                w_tag_exists(term.text, False),
                                user_exists_filter(StoredWorkflow.user_id, term.text),
                            ],
                            term,
                        )
                    )
        stmt = stmt.where(StoredWorkflow.deleted == (true() if show_deleted else false())).distinct()
        if include_total_count:
            total_matches = get_count(trans.sa_session, stmt)
        else:
            total_matches = None
        if payload.sort_by is None:
            if user:
                stmt = stmt.order_by(desc(StoredWorkflow.user == user))
            stmt = stmt.order_by(desc(StoredWorkflow.update_time))
        else:
            sort_column = getattr(StoredWorkflow, payload.sort_by)
            stmt = apply_sort_column(stmt, sort_column, payload.sort_desc, StoredWorkflow.id)
        if payload.limit is not None:
            stmt = stmt.limit(payload.limit)
        if payload.offset is not None:
            stmt = stmt.offset(payload.offset)
        result = trans.sa_session.scalars(stmt).unique()
        return result, total_matches

    def curated_index_query(
        self, trans: ProvidesUserContext, payload: CuratedWorkflowsQueryPayload, owners: list[str]
    ) -> tuple[list[StoredWorkflow], int]:
        """Published workflows owned by an explicit, config-driven allowlist of usernames.

        Kept separate from `index_query` because that method's `show_shared` defaulting and
        `is:` search handling raise 400s for the anonymous callers this endpoint serves, and
        because the curated tab's ordering must not depend on who is asking.
        """
        stmt = (
            select(StoredWorkflow)
            .join(StoredWorkflow.user)
            .where(User.deleted == false())
            .where(user_in_filter(StoredWorkflow.user_id, owners))
            .where(StoredWorkflow.published == true())
            .where(StoredWorkflow.deleted == false())
            .where(StoredWorkflow.hidden == false())
        )

        def w_tag_exists(term_text: str, quoted: bool):
            # Restricted to the owner's own tags: anyone who can see a published
            # workflow can tag it, and this endpoint is anonymous, so an
            # unrestricted filter would let a stranger's private tag both surface
            # on the card and be used to find the workflow.
            return tag_exists_filter(
                StoredWorkflowTagAssociation,
                StoredWorkflowTagAssociation.stored_workflow_id,
                StoredWorkflow.id,
                term_text,
                quoted,
                tag_user_id_column=StoredWorkflowTagAssociation.user_id,
                owner_id_column=StoredWorkflow.user_id,
            )

        if payload.search:
            # Parsed by the catalog module rather than restated here: the two
            # serving modes must accept the same filter vocabulary and the same
            # term cap, or a query works on one deployment and not the other.
            parsed_search = parse_curated_search(payload.search)
            for term in parsed_search.terms:
                if isinstance(term, FilteredTerm):
                    if term.filter == "name":
                        stmt = stmt.where(text_column_filter(StoredWorkflow.name, term))
                    elif term.filter == "tag":
                        stmt = stmt.where(w_tag_exists(term.text, term.quoted))
                    elif term.filter in ("collection", "is"):
                        # Collections are an IWC grouping, and is:runnable rests on the
                        # catalog's tool check, which local rows don't get; neither matches here.
                        stmt = stmt.where(false())
                elif isinstance(term, RawTextTerm):
                    owner_annotation_exists = owner_annotation_exists_filter(
                        StoredWorkflowAnnotationAssociation,
                        StoredWorkflowAnnotationAssociation.stored_workflow_id,
                        StoredWorkflow.id,
                        StoredWorkflow.user_id,
                        term.text,
                    )
                    stmt = stmt.where(
                        raw_text_column_filter(
                            [StoredWorkflow.name, w_tag_exists(term.text, False), owner_annotation_exists], term
                        )
                    )

        # Counted before the eager-load options go on, so the count statement is
        # plainly just the filters. No DISTINCT: every tag predicate above is a
        # correlated EXISTS and the only join is many-to-one, so nothing here
        # multiplies rows the way index_query's outer join on tags does.
        total_matches = get_count(trans.sa_session, stmt)

        latest_workflow_load = joinedload(StoredWorkflow.latest_workflow)
        latest_workflow_load = latest_workflow_load.undefer(Workflow.step_count)  # type: ignore[arg-type]
        latest_workflow_load = latest_workflow_load.lazyload(Workflow.steps)
        # selectinload for the collections: joinedload would return one row per
        # annotation x tag combination, each repeating every workflow column.
        stmt = stmt.options(selectinload(StoredWorkflow.annotations))
        stmt = stmt.options(selectinload(StoredWorkflow.owner_tags))
        stmt = stmt.options(joinedload(StoredWorkflow.user))
        stmt = stmt.options(latest_workflow_load)

        # sort_expression rather than apply_sort_column: this is not a SELECT
        # DISTINCT, so the extra selected column that helper adds buys nothing.
        # The tiebreaker follows the sort direction, as the catalog's does.
        sort_column = sort_expression(StoredWorkflow.name if payload.sort_by == "name" else StoredWorkflow.update_time)
        if payload.sort_desc is False:
            stmt = stmt.order_by(sort_column, StoredWorkflow.id)
        else:
            stmt = stmt.order_by(sort_column.desc(), StoredWorkflow.id.desc())

        stmt = stmt.limit(payload.limit).offset(payload.offset)
        return list(trans.sa_session.scalars(stmt).unique().all()), total_matches

    def trs_imports(
        self, sa_session: scoped_session, user_id: int, trs_tool_ids: Collection[str]
    ) -> dict[str, tuple[int, str | None]]:
        """Map each of ``trs_tool_ids`` the user has imported to (stored workflow id, imported version).

        Only the user's own live, visible workflows count, and only while their latest
        revision is the import: an editor save drops source_metadata, as it does for
        get_workflow_by_trs_id_and_version. When the same TRS tool was imported more
        than once, the most recent import wins.
        """
        if not trs_tool_ids:
            return {}
        stmt = (
            select(StoredWorkflow.id, Workflow.source_metadata)
            .join(Workflow, Workflow.id == StoredWorkflow.latest_workflow_id)
            .where(StoredWorkflow.user_id == user_id)
            .where(StoredWorkflow.deleted == false())
            # Subworkflows pulled in by TRS are hidden copies that carry the same metadata.
            .where(StoredWorkflow.hidden == false())
            # Only the rows the caller asked about, so the cost doesn't grow with every
            # URL or TRS import the user has ever made.
            .where(to_json(sa_session, Workflow.source_metadata, ["trs_tool_id"]).in_(list(trs_tool_ids)))
            .order_by(StoredWorkflow.id.desc())
        )
        imports: dict[str, tuple[int, str | None]] = {}
        for stored_workflow_id, source_metadata in sa_session.execute(stmt):
            trs_tool_id = source_metadata["trs_tool_id"]
            if trs_tool_id not in imports:
                imports[trs_tool_id] = (stored_workflow_id, source_metadata.get("trs_version_id"))
        return imports

    def get_stored_workflow(self, trans: ProvidesUserContext, workflow_id, by_stored_id=True) -> StoredWorkflow:
        """Use a supplied ID (UUID or encoded stored workflow ID) to find
        a workflow.
        """
        if util.is_uuid(workflow_id):
            workflow_uuid = uuid.UUID(workflow_id)
        else:
            workflow_uuid = None
            workflow_id = workflow_id if isinstance(workflow_id, int) else decode_id(self.app, workflow_id)

        stored_workflow = _get_stored_workflow(trans.sa_session, workflow_uuid, workflow_id, by_stored_id)

        if stored_workflow is None:
            if not by_stored_id:
                # May have a subworkflow without attached StoredWorkflow object, this was the default prior to 20.09 release.
                workflow = trans.sa_session.get(Workflow, workflow_id)
                stored_workflow = self.attach_stored_workflow(trans=trans, workflow=workflow)
                if stored_workflow:
                    return stored_workflow
            raise exceptions.ObjectNotFound("No such workflow found.")
        return stored_workflow

    def get_stored_accessible_workflow(
        self, trans: ProvidesUserContext, workflow_id, by_stored_id=True
    ) -> StoredWorkflow:
        """Get a stored workflow from an encoded id or UUID and
        make sure it is accessible to the user.
        """
        stored_workflow = self.get_stored_workflow(trans, workflow_id, by_stored_id=by_stored_id)

        # check to see if user has permissions to selected workflow
        if stored_workflow.user != trans.user and not trans.user_is_admin and not stored_workflow.importable:
            stmt = select(StoredWorkflowUserShareAssociation).filter_by(
                user=trans.user, stored_workflow=stored_workflow
            )
            if get_count(trans.sa_session, stmt) == 0:
                message = "Workflow is neither importable, nor owned by or shared with current user"
                raise exceptions.ItemAccessibilityException(message)

        return stored_workflow

    def get_stored_owned_workflow(self, trans: ProvidesUserContext, workflow_id, by_stored_id=True) -> StoredWorkflow:
        """Get a stored workflow and make sure the user owns it (or is an admin)."""
        stored_workflow = self.get_stored_workflow(trans, workflow_id, by_stored_id=by_stored_id)
        self.check_security(trans, stored_workflow, check_ownership=True)
        return stored_workflow

    def attach_stored_workflow(self, trans: ProvidesUserContext, workflow):
        """Attach and return stored workflow if possible."""
        # Imported Subworkflows are not created with a StoredWorkflow association
        # To properly serialize them we do need a StoredWorkflow, so we create and attach one here.
        # We hide the new StoredWorkflow to avoid cluttering the default workflow view.
        if workflow and workflow.stored_workflow is None and self.check_security(trans, has_workflow=workflow):
            owner = workflow.top_level_stored_workflow.user
            stored_workflow = StoredWorkflow(user=owner, name=workflow.name, workflow=workflow, hidden=True)
            trans.sa_session.add(stored_workflow)
            commit_unless_deferred(trans.sa_session)
            return stored_workflow

    def get_accessible_workflow(self, trans: ProvidesUserContext, encoded_workflow_id) -> Workflow:
        """Get a workflow (non-stored) from an encoded workflow id and make sure the user can
        access its stored workflow: owns it, or it is importable or shared with the user.
        """
        workflow = trans.sa_session.get(Workflow, decode_id(self.app, encoded_workflow_id))
        if workflow is None:
            raise exceptions.ObjectNotFound("No such workflow found.")
        self.get_stored_accessible_workflow(trans, workflow.top_level_stored_workflow.id)
        return workflow

    def get_owned_workflow(self, trans: ProvidesUserContext, encoded_workflow_id):
        """Get a workflow (non-stored) from an encoded workflow id and
        make sure it is owned by the user (or the user is an admin).
        """
        workflow_id = decode_id(self.app, encoded_workflow_id)
        workflow = trans.sa_session.get(Workflow, workflow_id)
        self.check_security(trans, workflow, check_ownership=True)
        return workflow

    def check_security(self, trans: ProvidesUserContext, has_workflow, check_ownership=True, check_accessible=True):
        """check accessibility or ownership of workflows, storedworkflows, and
        workflowinvocations. Throw an exception or returns True if user has
        needed level of access.
        """
        if not check_ownership and not check_accessible:
            return True

        # If given an invocation verify ownership of invocation
        if isinstance(has_workflow, model.WorkflowInvocation):
            # We use the owner of the history that is associated to the invocation as a proxy
            # for the owner of the invocation.
            security_check(
                trans, has_workflow.history, check_ownership=check_ownership, check_accessible=check_accessible
            )
            return True

        # stored workflow contains security stuff - follow that workflow to
        # that unless given a stored workflow.
        if isinstance(has_workflow, model.Workflow):
            stored_workflow = has_workflow.top_level_stored_workflow
        else:
            stored_workflow = has_workflow

        if stored_workflow.user != trans.user and not trans.user_is_admin:
            if check_ownership:
                raise exceptions.ItemOwnershipException()
            # else check_accessible...
            stmt = select(StoredWorkflowUserShareAssociation).filter_by(
                user=trans.user, stored_workflow=stored_workflow
            )
            if get_count(trans.sa_session, stmt) == 0:
                raise exceptions.ItemAccessibilityException()

        return True

    def get_workflow_svg_from_id(self, trans: ProvidesHistoryContext, id, version=None, for_embed=False) -> bytes:
        stored = self.get_stored_accessible_workflow(trans, id)
        workflow = stored.get_internal_version(version)
        return self.get_workflow_svg(trans, workflow, for_embed=for_embed)

    def get_workflow_svg(self, trans: ProvidesHistoryContext, workflow, for_embed=False) -> bytes:
        try:
            svg = self._workflow_to_svg_canvas(trans, workflow, for_embed=for_embed)
            s = STANDALONE_SVG_TEMPLATE % svg.tostring()
            return s.encode("utf-8")
        except Exception:
            message = (
                "Galaxy is unable to create the SVG image. Please check your workflow, there might be missing tools."
            )
            raise exceptions.MessageException(message)

    def _workflow_to_svg_canvas(self, trans: ProvidesHistoryContext, workflow, for_embed=False):
        workflow_canvas = WorkflowCanvas()
        for step in workflow.steps:
            # Load from database representation
            module = module_factory.from_workflow_step(trans, step, view_only=True)
            module_name = module.get_name()
            module_data_inputs = module.get_data_inputs()
            module_data_outputs = module.get_data_outputs()
            workflow_canvas.populate_data_for_step(
                step,
                module_name,
                module_data_inputs,
                module_data_outputs,
            )
        workflow_canvas.add_steps()
        return workflow_canvas.finish(for_embed=for_embed)

    def get_invocation(
        self, trans: ProvidesUserContext, decoded_invocation_id: int, check_ownership=True, check_accessible=True
    ) -> WorkflowInvocation:
        workflow_invocation = _get_invocation(trans.sa_session, decoded_invocation_id)
        if not workflow_invocation:
            encoded_wfi_id = trans.security.encode_id(decoded_invocation_id)
            message = f"'{encoded_wfi_id}' is not a valid workflow invocation id"
            raise exceptions.ObjectNotFound(message)
        self.check_security(
            trans, workflow_invocation, check_ownership=check_ownership, check_accessible=check_accessible
        )
        return workflow_invocation

    def get_invocation_report(self, trans: ProvidesUserContext, invocation_id, **kwd):
        decoded_workflow_invocation_id = (
            trans.security.decode_id(invocation_id) if isinstance(invocation_id, str) else invocation_id
        )
        workflow_invocation = self.get_invocation(
            trans, decoded_workflow_invocation_id, check_ownership=False, check_accessible=True
        )
        generator_plugin_type = kwd.get("generator_plugin_type")
        runtime_report_config_json = kwd.get("runtime_report_config_json")
        invocation_markdown = kwd.get("invocation_markdown", None)
        target_format = kwd.get("format", "json")
        if invocation_markdown:
            runtime_report_config_json = {"markdown": invocation_markdown}
        return generate_report(
            trans,
            workflow_invocation,
            runtime_report_config_json=runtime_report_config_json,
            plugin_type=generator_plugin_type,
            target_format=target_format,
        )

    def request_invocation_cancellation(self, trans: ProvidesUserContext, decoded_invocation_id: int):
        workflow_invocation = self.get_invocation(trans, decoded_invocation_id, check_ownership=True)
        self._cancel_invocation(trans, workflow_invocation)
        trans.sa_session.commit()

        return workflow_invocation

    def _cancel_invocation(self, trans: ProvidesUserContext, workflow_invocation: WorkflowInvocation) -> None:
        being_scheduled = workflow_invocation.active
        if not workflow_invocation.cancel():
            return
        workflow_invocation.add_message(InvocationCancellationUserRequest(reason="user_request"))
        trans.sa_session.add(workflow_invocation)
        if not workflow_invocation.scheduled_by_parent:
            # The monitor goes on from here.
            return
        if being_scheduled:
            # With the invocation that the monitor schedules, to not interfere with it while it creates jobs.
            if parent := workflow_invocation.parent_invocation:
                self._cancel_invocation(trans, parent)
        else:
            workflow_invocation.cancel_invocation_steps()
            workflow_invocation.mark_cancelled()

    def get_invocation_step(
        self,
        trans: ProvidesUserContext,
        decoded_workflow_invocation_step_id,
        check_ownership: bool = True,
        check_accessible: bool = True,
    ) -> WorkflowInvocationStep:
        try:
            workflow_invocation_step = trans.sa_session.get(WorkflowInvocationStep, decoded_workflow_invocation_step_id)
        except Exception:
            raise exceptions.ObjectNotFound()
        self.check_security(
            trans,
            workflow_invocation_step.workflow_invocation,
            check_ownership=check_ownership,
            check_accessible=check_accessible,
        )
        return workflow_invocation_step

    def update_invocation_step(self, trans: ProvidesHistoryContext, decoded_workflow_invocation_step_id, action):
        if action is None:
            raise exceptions.RequestParameterMissingException(
                "Updating workflow invocation step requires an action parameter. "
            )

        workflow_invocation_step = self.get_invocation_step(trans, decoded_workflow_invocation_step_id)
        workflow_invocation = workflow_invocation_step.workflow_invocation
        if not workflow_invocation.active:
            raise exceptions.RequestParameterInvalidException(
                "Attempting to modify the state of a completed workflow invocation."
            )

        step = workflow_invocation_step.workflow_step
        module = module_factory.from_workflow_step(trans, step)
        performed_action = module.do_invocation_step_action(step, action)
        workflow_invocation_step.action = performed_action
        trans.sa_session.add(workflow_invocation_step)
        trans.sa_session.commit()
        return workflow_invocation_step

    def _invocation_search_filters(self, search: str | None) -> tuple[list, list]:
        """Translate an invocation index search into filters on the workflow and on the history."""
        workflow_filters: list = []
        history_filters: list = []
        workflow_ids: list[int] = []
        history_ids: list[int] = []
        if search:
            for term in filter_terms(parse_filters_structured(search, INVOCATION_INDEX_SEARCH_FILTERS)).terms:
                if isinstance(term, RawTextTerm):
                    workflow_filters.append(raw_text_column_filter([StoredWorkflow.name], term))
                elif term.filter == "workflow_id":
                    workflow_ids.append(decode_id(self.app, term.text))
                elif term.filter == "history_id":
                    history_ids.append(decode_id(self.app, term.text))
                elif term.filter == "history":
                    history_filters.append(text_column_filter(History.name, term))
                else:
                    workflow_filters.append(text_column_filter(StoredWorkflow.name, term))
        if workflow_ids:
            workflow_filters.append(StoredWorkflow.id.in_(workflow_ids))
        if history_ids:
            history_filters.append(History.id.in_(history_ids))
        return workflow_filters, history_filters

    def build_invocations_query(
        self,
        trans: ProvidesUserContext,
        stored_workflow_id=None,
        history_id=None,
        job_id=None,
        user_id=None,
        include_terminal=True,
        limit=None,
        offset=None,
        sort_by=None,
        sort_desc=None,
        include_nested_invocations=True,
        check_ownership=True,
        search: str | None = None,
    ) -> tuple[list, int]:
        """Get invocations owned by the current user."""

        workflow_filters, history_filters = self._invocation_search_filters(search)
        stmt = select(WorkflowInvocation)
        if stored_workflow_id is not None:
            stored_workflow = trans.sa_session.get(StoredWorkflow, stored_workflow_id)
            if not stored_workflow:
                raise exceptions.ObjectNotFound()
        if stored_workflow_id is not None or workflow_filters:
            stmt = stmt.join(Workflow)
        if stored_workflow_id is not None:
            stmt = stmt.where(Workflow.stored_workflow_id == stored_workflow_id)
        if workflow_filters:
            stmt = stmt.join(StoredWorkflow, Workflow.stored_workflow_id == StoredWorkflow.id).where(*workflow_filters)
        if user_id is not None or history_filters:
            stmt = stmt.join(History)
        if user_id is not None:
            stmt = stmt.where(History.user_id == user_id)
        if history_filters:
            stmt = stmt.where(*history_filters)
        if history_id is not None:
            stmt = stmt.where(WorkflowInvocation.history_id == history_id)
        if job_id is not None:
            stmt = stmt.join(WorkflowInvocationStep).where(WorkflowInvocationStep.job_id == job_id)
        if not include_terminal:
            stmt = stmt.where(WorkflowInvocation.state.in_(WorkflowInvocation.non_terminal_states))
        if not include_nested_invocations:
            subquery = (
                select(WorkflowInvocationToSubworkflowInvocationAssociation.id)
                .where(
                    WorkflowInvocationToSubworkflowInvocationAssociation.subworkflow_invocation_id
                    == WorkflowInvocation.id
                )
                .exists()
            )
            stmt = stmt.where(~subquery)

        total_matches = get_count(trans.sa_session, stmt)

        if sort_by:
            sort_column = getattr(WorkflowInvocation, sort_by)
            if sort_desc:
                sort_column = sort_column.desc()
        else:
            sort_column = WorkflowInvocation.id.desc()
        stmt = stmt.order_by(sort_column)

        if limit is not None:
            stmt = stmt.limit(limit)
        if offset is not None:
            stmt = stmt.offset(offset)

        # Load the page's histories in one query, since `check_security` reads each row's history.
        stmt = stmt.options(selectinload(WorkflowInvocation.history))

        invocations = [
            inv
            for inv in trans.sa_session.scalars(stmt)
            if self.check_security(trans, inv, check_ownership=check_ownership, check_accessible=True)
        ]
        return invocations, total_matches


MissingToolsT = list[tuple[str, str, str | None, str]]


class CreatedWorkflow(NamedTuple):
    stored_workflow: StoredWorkflow
    workflow: model.Workflow
    missing_tools: MissingToolsT
    # validation errors of the workflow's input parameter steps, for the import response
    input_errors: list[str]


class SubworkflowUpgradeTarget(NamedTuple):
    workflow: Workflow
    # Set when the step couldn't be upgraded as asked and kept its version.
    warning: str | None = None
    # Whether ``workflow`` belongs to another user and the step gets a copy of it.
    copied: bool = False


class RefactorRequest(RefactorActions):
    style: str = "export"
    version: int | None = None


class WorkflowSerializer(sharable.SharableModelSerializer):
    """
    Interface/service object for serializing stored workflows into dictionaries.

    These are used for simple workflow operations - much more detailed serialization operations
    that allow recovering the workflow in its entirity or rendering it in a workflow
    editor are available inside the WorkflowContentsManager.
    """

    model_manager_class = WorkflowsManager
    SINGLE_CHAR_ABBR = "w"

    def __init__(self, app: MinimalManagerApp):
        super().__init__(app)

    def add_serializers(self):
        super().add_serializers()
        self.serializers.update({})


def _check_step_input_value_from(module: WorkflowModule, step: model.WorkflowStep, input_name: str) -> None:
    """Refuse a step input ``value_from`` that the scheduler would not apply."""
    where = f"Step {workflow_step_name(step)}, input '{input_name}'"
    if not isinstance(module, (ToolModule, SubWorkflowModule)):
        raise exceptions.RequestParameterInvalidException(
            f"{where}: valueFrom (value_from) is supported on tool and subworkflow steps only."
        )
    if "|" in input_name:
        raise exceptions.RequestParameterInvalidException(
            f"{where}: valueFrom (value_from) is not supported on a parameter inside a conditional, repeat or section."
        )
    input_types = {input_dict["name"]: input_dict["input_type"] for input_dict in module.get_all_inputs()}
    if input_types.get(input_name) in ("dataset", "dataset_collection"):
        raise exceptions.RequestParameterInvalidException(
            f"{where}: valueFrom (value_from) is supported on parameter inputs only, not on data or collection inputs."
        )


def _step_pja_dict(step):
    pja_dict = {}
    for pja in step.post_job_actions:
        pja_dict[pja.action_type + pja.output_name] = dict(
            action_type=pja.action_type, output_name=pja.output_name, action_arguments=pja.action_arguments
        )
    return pja_dict


class WorkflowStateResolutionOptions(BaseModel):
    # fill in default tool state when updating, may change tool_state
    fill_defaults: bool = False
    # If True, assume all tool state coming from generated form instead of potentially simpler json stored in DB/exported
    from_tool_form: bool = False
    # If False, allow running with less exact tool versions
    exact_tools: bool = True


class WorkflowUpdateOptions(WorkflowStateResolutionOptions):
    # Only used internally, don't set. If using the API assume updating the workflows
    # representation with name or annotation for instance, updates the corresponding
    # stored workflow
    update_stored_workflow_attributes: bool = True
    allow_missing_tools: bool = False
    dry_run: bool = False


class RawWorkflowDescription:
    def __init__(self, as_dict, workflow_path: str | None = None):
        self.as_dict = as_dict
        self.workflow_path = workflow_path


class WorkflowContentsManager(UsesAnnotations):
    def __init__(self, app: MinimalManagerApp, trs_proxy: TrsProxy):
        self.app = app
        self.trs_proxy = trs_proxy
        self._resource_mapper_function = get_resource_mapper_function(app)

    def ensure_raw_description(self, dict_or_raw_description):
        if not isinstance(dict_or_raw_description, RawWorkflowDescription):
            dict_or_raw_description = RawWorkflowDescription(dict_or_raw_description)
        return dict_or_raw_description

    def read_workflow_from_path(self, app, user, path, allow_in_directory=None) -> model.Workflow:
        trans = WorkRequestContext(app=self.app, user=user)

        as_dict = {"src": "from_path", "path": path}
        workflow_class, as_dict, object_id = artifact_class(trans, as_dict, allow_in_directory=allow_in_directory)
        assert workflow_class == "GalaxyWorkflow"
        # Format 2 Galaxy workflow.
        galaxy_interface = None
        import_options = ImportOptions()
        import_options.deduplicate_subworkflows = True
        # leave steps written without a position unplaced, so the editor lays them out
        import_options.default_positions = False
        as_dict = python_to_workflow(as_dict, galaxy_interface, workflow_directory=None, import_options=import_options)
        raw_description = RawWorkflowDescription(as_dict)
        created_workflow = self.build_workflow_from_raw_description(trans, raw_description, WorkflowCreateOptions())
        return created_workflow.workflow

    def normalize_workflow_format(self, trans: ProvidesUserContext, as_dict):
        """Process incoming workflow descriptions for consumption by other methods.

        Currently this mostly means converting format 2 workflows into standard Galaxy
        workflow JSON for consumption for the rest of this module. In the future we will
        want to be a lot more precise about this - preserve the original description along
        side the data model and apply updates in a way that largely preserves YAML structure
        so workflows can be extracted.
        """
        workflow_directory = None
        workflow_path = None

        if as_dict.get("src", None) == "from_path":
            if not trans.user_is_admin:
                raise exceptions.AdminRequiredException()

            workflow_path = as_dict.get("path")
            workflow_directory = os.path.normpath(os.path.dirname(workflow_path))

        workflow_class, as_dict, object_id = artifact_class(trans, as_dict)
        if workflow_class == "GalaxyWorkflow" or "yaml_content" in as_dict:
            # Format 2 Galaxy workflow.
            galaxy_interface = None
            import_options = ImportOptions()
            import_options.deduplicate_subworkflows = True
            # leave steps written without a position unplaced, so the editor lays them out
            import_options.default_positions = False
            try:
                as_dict = python_to_workflow(
                    as_dict, galaxy_interface, workflow_directory=workflow_directory, import_options=import_options
                )
            except ValidationError:
                # A ValueError, too, but one that is already reported with the fields that are wrong.
                raise
            except (yaml.YAMLError, ValueError) as e:
                log.debug("Could not convert Format 2 workflow", exc_info=True)
                raise exceptions.MalformedContents(str(e))
        return RawWorkflowDescription(as_dict, workflow_path)

    def build_workflow_from_raw_description(
        self,
        trans: ProvidesHistoryContext,
        raw_workflow_description,
        workflow_create_options: "WorkflowCreateOptions",
        source=None,
        add_to_menu=False,
        hidden=False,
        is_subworkflow=False,
        resolving_urls: frozenset[str] = frozenset(),
    ) -> CreatedWorkflow:
        data = raw_workflow_description.as_dict
        # Put parameters in workflow mode
        trans.workflow_building_mode = workflow_building_modes.ENABLED
        # If there's a source, put it in the workflow name.
        if "name" not in data:
            raise exceptions.RequestParameterInvalidException("Invalid workflow format detected, it has no name.")

        workflow_input_name = data["name"]
        imported_sufix = f"(imported from {source})"
        if source and imported_sufix not in workflow_input_name:
            name = f"{workflow_input_name} {imported_sufix}"
        else:
            name = workflow_input_name
        workflow, missing_tool_tups, input_errors = self._workflow_from_raw_description(
            trans,
            raw_workflow_description,
            workflow_create_options,
            name=name,
            is_subworkflow=is_subworkflow,
            resolving_urls=resolving_urls,
        )
        if "uuid" in data:
            workflow.uuid = data["uuid"]

        # Connect up
        stored = model.StoredWorkflow()
        stored.from_path = raw_workflow_description.workflow_path
        stored.name = workflow.name
        workflow.stored_workflow = stored
        stored.latest_workflow = workflow
        stored.user = trans.user
        # An update builds embedded subworkflows with WorkflowUpdateOptions, which has no `publish`.
        stored.published = (
            isinstance(workflow_create_options, WorkflowCreateOptions) and workflow_create_options.publish
        )
        stored.hidden = hidden
        if data.get("annotation"):
            annotation = sanitize_html(data["annotation"])
            self.add_item_annotation(trans.sa_session, stored.user, stored, annotation)
        workflow_tags = data.get("tags", [])
        trans.tag_handler.set_tags_from_list(user=trans.user, item=stored, new_tags_list=workflow_tags, flush=False)

        # Persist
        trans.sa_session.add(stored)

        if add_to_menu:
            if trans.user.stored_workflow_menu_entries is None:
                trans.user.stored_workflow_menu_entries = []
            menuEntry = model.StoredWorkflowMenuEntry()
            menuEntry.stored_workflow = stored
            trans.user.stored_workflow_menu_entries.append(menuEntry)

        commit_unless_deferred(trans.sa_session)

        return CreatedWorkflow(
            stored_workflow=stored, workflow=workflow, missing_tools=missing_tool_tups, input_errors=input_errors
        )

    def update_workflow_from_raw_description(
        self,
        trans: ProvidesHistoryContext,
        stored_workflow: StoredWorkflow,
        raw_workflow_description: RawWorkflowDescription,
        workflow_update_options: WorkflowUpdateOptions,
    ) -> tuple[Workflow, list[str]]:
        raw_workflow_description = self.ensure_raw_description(raw_workflow_description)

        # Put parameters in workflow mode
        trans.workflow_building_mode = workflow_building_modes.ENABLED
        dry_run = workflow_update_options.dry_run
        workflow, missing_tool_tups, _ = self._workflow_from_raw_description(
            trans,
            raw_workflow_description,
            workflow_update_options,
            name=stored_workflow.name,
            dry_run=dry_run,
        )

        if missing_tool_tups and not workflow_update_options.allow_missing_tools:
            errors = [
                f"Step {int(missing_tool_tup[3]) + 1}: Requires tool '{missing_tool_tup[0]}'."
                for missing_tool_tup in missing_tool_tups
            ]
            raise MissingToolsException(workflow, errors)

        if report_markdown := (workflow.reports_config or {}).get("markdown"):
            try:
                validate_galaxy_markdown_fence_types(report_markdown)
            except ValueError as e:
                raise exceptions.MalformedContents(f"Invalid workflow report: {e}")

        # Connect up
        if not dry_run:
            workflow.stored_workflow = stored_workflow
            stored_workflow.latest_workflow = workflow
        else:
            stored_workflow = model.StoredWorkflow()  # detached
            stored_workflow.latest_workflow = workflow
            workflow.stored_workflow = stored_workflow

        data = raw_workflow_description.as_dict
        if isinstance(data, str):
            data = json.loads(data)
        if "tags" in data:
            trans.tag_handler.set_tags_from_list(
                trans.user,
                stored_workflow,
                data["tags"],
                flush=False,
            )

        if workflow_update_options.update_stored_workflow_attributes:
            update_dict = raw_workflow_description.as_dict
            if "name" in update_dict:
                sanitized_name = sanitize_html(update_dict["name"])
                if not sanitized_name:
                    raise exceptions.RequestParameterInvalidException("Workflow must have a valid name")
                workflow.name = sanitized_name
                stored_workflow.name = sanitized_name
            if update_dict.get("annotation") is not None:
                newAnnotation = sanitize_html(update_dict["annotation"])
                sa_session = None if dry_run else trans.sa_session
                self.add_item_annotation(sa_session, stored_workflow.user, stored_workflow, newAnnotation)

        # Persist
        if not dry_run:
            commit_unless_deferred(trans.sa_session)
            if stored_workflow.from_path:
                self._sync_stored_workflow(trans, stored_workflow)
        # Return something informative
        errors = []
        if workflow.has_errors:
            errors.append("Some steps in this workflow have validation errors")
        if workflow.has_cycles:
            errors.append("This workflow contains cycles")
        return workflow, errors

    def _workflow_from_raw_description(
        self,
        trans: ProvidesHistoryContext,
        raw_workflow_description,
        workflow_state_resolution_options: "WorkflowCreateOptions | WorkflowUpdateOptions",
        name,
        is_subworkflow: bool = False,
        **kwds,
    ) -> tuple[model.Workflow, MissingToolsT, list[str]]:
        # don't commit the workflow or attach its part to the sa session - just build a
        # a transient model to operate on or render.
        dry_run = kwds.pop("dry_run", False)
        resolving_urls: frozenset[str] = kwds.pop("resolving_urls", frozenset())

        data = raw_workflow_description.as_dict
        if isinstance(data, str):
            data = json.loads(data)

        # Create new workflow from source data
        workflow = model.Workflow()
        workflow.name = name

        if "report" in data:
            workflow.reports_config = data["report"]
        workflow.license = data.get("license")
        workflow.creator_metadata = data.get("creator")

        if "logo_url" in data:
            workflow.logo_url = data["logo_url"]

        if dois := data.get("doi", None):
            for doi in dois:
                if not util.validate_doi(doi):
                    raise exceptions.RequestParameterInvalidException(f"Invalid DOI format: {doi}")
            workflow.doi = data["doi"]
        if is_based_on := data.get("is_based_on"):
            try:
                BASED_ON_ADAPTER.validate_python(is_based_on)
            except ValidationError as e:
                raise exceptions.RequestParameterInvalidException(f"Invalid is_based_on: {e}")
            workflow.is_based_on = is_based_on
        try:
            if "help" in data:
                workflow.help = data["help"]
            if "readme" in data:
                workflow.readme = data["readme"]
        except ValueError as e:
            raise exceptions.RequestParameterInvalidException(str(e))

        if (
            isinstance(workflow_state_resolution_options, WorkflowCreateOptions)
            and workflow_state_resolution_options.archive_source
        ):
            source_metadata = {}
            if workflow_state_resolution_options.archive_source in ("trs_tool", "trs_url"):
                source_metadata["trs_tool_id"] = workflow_state_resolution_options.trs_tool_id
                source_metadata["trs_version_id"] = workflow_state_resolution_options.trs_version_id
                source_metadata["trs_server"] = workflow_state_resolution_options.trs_server
                source_metadata["trs_url"] = workflow_state_resolution_options.trs_url
            elif not workflow_state_resolution_options.archive_source.startswith("file://"):  # URL import
                source_metadata["url"] = workflow_state_resolution_options.archive_source
            workflow_state_resolution_options.archive_source = None  # so trs_id is not set for subworkflows
            workflow.source_metadata = source_metadata

        # Assume no errors until we find a step that has some
        workflow.has_errors = False
        # Create each step
        steps: list[model.WorkflowStep] = []
        # The editor will provide ids for each step that we don't need to save,
        # but do need to use to make connections
        steps_by_external_id: dict[str, model.WorkflowStep] = {}

        # Preload dependent workflows with locally defined content_ids.
        subworkflow_id_map = None
        if subworkflows := data.get("subworkflows"):
            subworkflow_id_map = {}
            for key, subworkflow_dict in subworkflows.items():
                subworkflow = self.__build_embedded_subworkflow(
                    trans, subworkflow_dict, workflow_state_resolution_options, resolving_urls=resolving_urls
                )
                subworkflow_id_map[key] = subworkflow

        # Keep track of tools required by the workflow that are not available in
        # the local Galaxy instance.  Each tuple in the list of missing_tool_tups
        # will be (tool_id, tool_name, tool_version, step_id).
        missing_tool_tups = []
        input_errors: list[str] = []
        for step_dict in self.__walk_step_dicts(data):
            if not dry_run:
                self.__load_subworkflows(
                    trans,
                    step_dict,
                    subworkflow_id_map,
                    workflow_state_resolution_options,
                    dry_run=dry_run,
                    resolving_urls=resolving_urls,
                )
            if step_dict.get("type") == "tool" and step_dict.get("tool_representation"):
                # Creating embedded tools commits the session. Resolve them before
                # outputs or post-job actions add partially built steps to it.
                step_dict["tool_uuid"] = ToolModule.resolve_tool_uuid(trans, step_dict)

        module_kwds = workflow_state_resolution_options.model_dump()
        module_kwds.update(kwds)  # TODO: maybe drop this?
        for step_dict in self.__walk_step_dicts(data):
            module, step = self.__module_from_dict(trans, steps, steps_by_external_id, step_dict, **module_kwds)
            if isinstance(module, ToolModule) and module.tool is None:
                missing_tool_tup = (module.tool_id, module.get_name(), module.tool_version, step_dict["id"])
                if missing_tool_tup not in missing_tool_tups:
                    missing_tool_tups.append(missing_tool_tup)
            if step_errors := module.get_errors():
                workflow.has_errors = True
                if isinstance(module, InputParameterModule):
                    input_errors.append(step_errors)

        # Second pass to deal with connections between steps
        self.__connect_workflow_steps(steps, steps_by_external_id, dry_run)

        workflow.has_cycles = True
        workflow.steps = steps
        if not is_subworkflow:
            validate_workflow_loops(workflow, trans.app.config.enable_beta_workflow_loop)
        # Safeguard: workflow was implicitly merged into this Session prior to SQLAlchemy 2.0.
        # when AT LEAST ONE step in steps belonged to a session.
        for step in steps:
            if ensure_object_added_to_session(workflow, object_in_session=step):
                break

        comments: list[model.WorkflowComment] = []
        comments_by_external_id: dict[str, model.WorkflowComment] = {}
        for comment_dict in data.get("comments", []):
            comment = model.WorkflowComment.from_dict(comment_dict)
            comments.append(comment)
            external_id = comment_dict.get("id")
            if external_id:
                comments_by_external_id[external_id] = comment

        workflow.comments = comments

        # populate parent_comment
        for comment, comment_dict in zip(comments, data.get("comments", [])):
            for step_external_id in comment_dict.get("child_steps", []):
                child_step = steps_by_external_id.get(step_external_id)
                if child_step:
                    child_step.parent_comment = comment

            for comment_external_id in comment_dict.get("child_comments", []):
                child_comment = comments_by_external_id.get(comment_external_id)
                if child_comment:
                    child_comment.parent_comment = comment

        # we can't reorder subworkflows, as step connections would become invalid
        if not is_subworkflow:
            # Order the steps if possible
            attach_ordered_steps(workflow)

        return workflow, missing_tool_tups, input_errors

    def workflow_to_dict(
        self,
        trans: ProvidesHistoryContext,
        stored: StoredWorkflow,
        style: str = "export",
        version: int | None = None,
        history: History | None = None,
        instance_id: int | None = None,
        preserve_external_subworkflow_links: bool = False,
    ) -> dict[str, Any]:
        """Export the workflow contents to a dictionary ready for JSON-ification and to be
        sent out via API for instance. There are three styles of export allowed 'export', 'instance', and
        'editor'. The Galaxy team will do its best to preserve the backward compatibility of the
        'export' style - this is the export method meant to be portable across Galaxy instances and over
        time. The 'editor' style is subject to rapid and unannounced changes. The 'instance' export
        option describes the workflow in a context more tied to the current Galaxy instance and includes
        fields like 'url' and 'url' and actual unencoded step ids instead of 'order_index'.

        If preserve_external_subworkflow_links is True, subworkflow steps whose subworkflow has
        source_metadata (indicating it was fetched from a URL or TRS) will preserve the external
        reference instead of embedding the full subworkflow content.
        """

        def to_format_2(wf_dict, **kwds):
            return from_galaxy_native(wf_dict, None, **kwds)

        if version is None and instance_id:
            # If the instance_id is provided, we need to extract the workflow instance via the version.
            for i, workflow in enumerate(reversed(stored.workflows)):
                if workflow.id == instance_id:
                    version = i
                    break
        workflow = stored.get_internal_version(version)
        if style == "export":
            style = self.app.config.default_workflow_export_format
        if style == "editor":
            wf_dict = self._workflow_to_dict_editor(trans, stored, workflow)
        elif style == "legacy":
            wf_dict = self._workflow_to_dict_instance(trans, stored, workflow=workflow, legacy=True)
        elif style == "instance":
            wf_dict = self._workflow_to_dict_instance(trans, stored, workflow=workflow, legacy=False)
        elif style == "run":
            wf_dict = self._workflow_to_dict_run(trans, stored, workflow=workflow, history=history or trans.history)
        elif style == "preview":
            wf_dict = self._workflow_to_dict_preview(trans, workflow=workflow)
        elif style == "format2":
            wf_dict = self._workflow_to_dict_export(
                trans,
                workflow=workflow,
                stored=stored,
                preserve_external_subworkflow_links=preserve_external_subworkflow_links,
            )
            wf_dict = to_format_2(wf_dict)
        elif style == "format2_wrapped_yaml":
            wf_dict = self._workflow_to_dict_export(
                trans,
                workflow=workflow,
                stored=stored,
                preserve_external_subworkflow_links=preserve_external_subworkflow_links,
            )
            wf_dict = to_format_2(wf_dict, json_wrapper=True)
        elif style == "ga":
            wf_dict = self._workflow_to_dict_export(
                trans,
                workflow=workflow,
                stored=stored,
                preserve_external_subworkflow_links=preserve_external_subworkflow_links,
            )
        else:
            raise exceptions.RequestParameterInvalidException(f"Unknown workflow style {style}")
        if style == "format2":
            # The format2 schema has no ``version`` key, and gxformat2 may give that name a
            # format version, so keep the revision index out of the document itself.
            return wf_dict
        if version is not None:
            wf_dict["version"] = version
            # If returning a run-form workflow for a specific version, use that version's name
            if style == "run":
                wf_dict["name"] = workflow.name
        else:
            wf_dict["version"] = len(stored.workflows) - 1
        return wf_dict

    def _sync_stored_workflow(self, trans: ProvidesHistoryContext, stored_workflow: StoredWorkflow) -> None:
        if trans.user_is_admin:
            workflow_path = stored_workflow.from_path
            assert workflow_path is not None
            self.store_workflow_to_path(
                workflow_path, stored_workflow=stored_workflow, workflow=stored_workflow.latest_workflow, trans=trans
            )

    def store_workflow_artifacts(
        self, directory: str, filename_base: str, workflow: Workflow, history: History, user: User | None
    ) -> None:
        modern_workflow_path = os.path.join(directory, f"{filename_base}.gxwf.yml")
        legacy_workflow_path = os.path.join(directory, f"{filename_base}.ga")
        abstract_cwl_workflow_path = os.path.join(directory, f"{filename_base}.abstract.cwl")
        for path in [legacy_workflow_path, modern_workflow_path, abstract_cwl_workflow_path]:
            self.store_workflow_to_path(
                path, stored_workflow=workflow.stored_workflow, workflow=workflow, history=history, user=user
            )
        try:
            cytoscape_path = os.path.join(directory, f"{filename_base}.html")
            to_cytoscape(modern_workflow_path, cytoscape_path)
        except Exception:
            # completely optional and currently broken so ignore...
            pass

    def store_workflow_to_path(
        self,
        workflow_path: str,
        stored_workflow: StoredWorkflow,
        workflow: Workflow,
        trans: ProvidesHistoryContext | None = None,
        history: History | None = None,
        user: User | None = None,
    ) -> None:
        if trans is None:
            trans = WorkRequestContext(app=self.app, user=user, history=history)

        with open(workflow_path, "w") as f:
            wf_dict = self._workflow_to_dict_export(trans, workflow=workflow, stored=stored_workflow)
            if workflow_path.endswith(".ga"):
                json.dump(wf_dict, f, indent=4)
            elif workflow_path.endswith(".abstract.cwl"):
                abstract_dict = from_dict(wf_dict)
                ordered_dump(abstract_dict, f)
            else:
                wf_dict = from_galaxy_native(wf_dict, None, json_wrapper=True)
                f.write(wf_dict["yaml_content"])

    def _workflow_to_dict_run(
        self, trans: ProvidesHistoryContext, stored: StoredWorkflow, workflow: Workflow, history: History | None = None
    ) -> dict[str, Any]:
        """
        Builds workflow dictionary used by run workflow form
        """
        if len(workflow.steps) == 0:
            raise exceptions.MessageException("Workflow cannot be run because it does not have any steps.")
        if has_cycles(workflow):
            raise exceptions.MessageException("Workflow cannot be run because it contains cycles.")
        self.app.workflow_manager.ensure_owns_user_defined_tools(trans.user, workflow)
        trans.workflow_building_mode = workflow_building_modes.USE_HISTORY
        module_injector = WorkflowModuleInjector(trans)
        has_upgrade_messages = False
        step_version_changes: list[str] = []
        missing_tools = []
        errors = {}
        module_injector.inject_all(workflow, exact_tools=False, ignore_tool_missing_exception=True)
        for step in workflow.steps:
            try:
                module_injector.compute_runtime_state(step)
            except exceptions.ToolMissingException as e:
                # FIXME: if a subworkflow lacks multiple tools we report only the first missing tool
                if e.tool_id not in missing_tools:
                    missing_tools.append(e.tool_id)
                continue
            if step.upgrade_messages:
                has_upgrade_messages = True
            if step.type in ("tool", "subworkflow", None):
                assert isinstance(step.module, (ToolModule, SubWorkflowModule))
                if step.module.version_changes:
                    step_version_changes.extend(step.module.version_changes)
                step_errors = step.module.get_errors()
                if step_errors:
                    errors[step.id] = step_errors
        if missing_tools:
            raise exceptions.MessageException(
                f"Following tools missing: {', '.join(missing_tools)}",
                missing_tool_ids=missing_tools,
            )
        step_order_indices = {}
        for step in workflow.steps:
            step_order_indices[step.id] = step.order_index
        step_models = []
        history_context = proxy_work_context_for_history(
            trans, history, workflow_building_mode=workflow_building_modes.USE_HISTORY
        )
        for step in workflow.steps:
            assert step.module is not None
            step_model = None
            if step.type == "tool":
                incoming: dict[str, Any] = {}
                tool_id = step.effective_tool_id
                tool = trans.app.toolbox.get_tool(
                    tool_id, tool_version=step.tool_version, tool_uuid=step.tool_uuid, user=trans.user
                )
                if not tool:
                    raise exceptions.MessageException(
                        f"Following tool missing or inaccessible: '{tool_id}/{step.tool_uuid}'"
                    )
                tool = trans.app.toolbox.materialize_tool(tool, reason="validation")
                assert step.state is not None
                params_to_incoming(incoming, tool.inputs, step.state.inputs, trans.app)
                step_model = tool.to_json(
                    trans, incoming, workflow_building_mode=workflow_building_modes.USE_HISTORY, history=history
                )
                step_model["post_job_actions"] = [
                    {
                        "short_str": ActionBox.get_short_str(pja),
                        "action_type": pja.action_type,
                        "output_name": pja.output_name,
                        "action_arguments": pja.action_arguments,
                    }
                    for pja in step.post_job_actions
                ]
            else:
                inputs = step.module.get_runtime_inputs(step, connections=step.output_connections)
                input_dicts = []
                for input in inputs.values():
                    input_dict = input.to_dict(history_context)
                    # Frontend paginates ``data`` / ``data_collection`` workflow
                    # input dropdowns directly against ``/api/histories/{id}/contents``;
                    # ship the precomputed accept-set (formats ∪ implicit-conversion
                    # sources) so the client can pass ``q=extension-in&qv=…``.
                    if isinstance(input, (DataToolParameter, DataCollectionToolParameter)):
                        accepted = input._acceptable_extensions()
                        input_dict["acceptable_extensions"] = sorted(accepted) if accepted else []
                    if step.type == "data_input" and input_dict.get("default_location"):
                        # Start with no selection so the default is used unless a dataset is picked.
                        input_dict["value"] = None
                    input_dicts.append(input_dict)
                if isinstance(step.module, InputParameterModule) and (warning := step.module.get_run_form_warning()):
                    for input_dict in input_dicts:
                        input_dict["warning"] = warning
                step_model = {"inputs": input_dicts}
            step_model["when"] = step.when_expression
            step_model["replacement_parameters"] = step.module.get_informal_replacement_parameters(step)
            step_model["step_type"] = step.type
            step_model["step_label"] = step.label
            step_model["step_name"] = step.module.get_name()
            step_model["step_version"] = step.module.get_version()
            step_model["step_index"] = step.order_index
            step_model["output_connections"] = []
            for oc in step.output_connections:
                assert oc.output_step_id is not None
                step_model["output_connections"].append(
                    {
                        "input_step_index": step_order_indices.get(oc.input_step_id),
                        "output_step_index": step_order_indices.get(oc.output_step_id),
                        "input_name": oc.input_name,
                        "output_name": oc.output_name,
                    }
                )
            if step.annotations:
                step_model["annotation"] = step.annotations[0].annotation
            if step.upgrade_messages:
                step_model["messages"] = step.upgrade_messages
            step_models.append(step_model)
        return {
            "id": trans.app.security.encode_id(stored.id),
            "workflow_id": trans.app.security.encode_id(workflow.id),
            "help": workflow.help,
            "history_id": trans.app.security.encode_id(history.id) if history else None,
            "name": stored.name,
            "owner": stored.user.username,
            "steps": step_models,
            "step_version_changes": step_version_changes,
            "has_upgrade_messages": has_upgrade_messages,
            "workflow_resource_parameters": self._workflow_resource_parameters(trans, stored, workflow),
        }

    def _workflow_to_dict_preview(self, trans: ProvidesHistoryContext, workflow):
        """
        Builds workflow dictionary containing input labels and values.
        Used to create embedded workflow previews.
        """
        if len(workflow.steps) == 0:
            raise exceptions.MessageException("Workflow cannot be run because it does not have any steps.")
        if has_cycles(workflow):
            raise exceptions.MessageException("Workflow cannot be run because it contains cycles.")

        def row_for_param(input_dict, param, raw_value, other_values, prefix, step):
            input_dict["label"] = param.get_label()
            value = None
            if isinstance(param, DataToolParameter) or isinstance(param, DataCollectionToolParameter):
                if (prefix + param.name) in step.input_connections_by_name:
                    conns = step.input_connections_by_name[prefix + param.name]
                    if not isinstance(conns, list):
                        conns = [conns]
                    value_list = [
                        f"Output '{conn.output_name}' from Step {int(conn.output_step.order_index) + 1}."
                        for conn in conns
                    ]
                    value = ",".join(value_list)
                else:
                    value = "Select at Runtime."
            else:
                value = param.value_to_display_text(raw_value) or "Unavailable."
            input_dict["value"] = value
            if hasattr(step, "upgrade_messages") and step.upgrade_messages and param.name in step.upgrade_messages:
                input_dict["upgrade_messages"] = step.upgrade_messages[param.name]

        def do_inputs(inputs, values, prefix, step, other_values=None):
            input_dicts = []
            for input in inputs.values():
                input_dict = {}
                input_dict["type"] = input.type
                if input.type == "repeat":
                    repeat_values = values[input.name]
                    if len(repeat_values) > 0:
                        input_dict["title"] = input.title_plural
                        nested_input_dicts = []
                        for i in range(len(repeat_values)):
                            nested_input_dict = {}
                            index = repeat_values[i]["__index__"]
                            nested_input_dict["title"] = f"{i + 1}. {input.title}"
                            try:
                                nested_input_dict["inputs"] = do_inputs(
                                    input.inputs,
                                    repeat_values[i],
                                    f"{prefix + input.name}_{str(index)}|",
                                    step,
                                    other_values,
                                )
                            except KeyError:
                                continue
                            nested_input_dicts.append(nested_input_dict)
                        input_dict["inputs"] = nested_input_dicts
                elif input.type == "conditional":
                    group_values = values[input.name]
                    new_prefix = f"{prefix + input.name}|"
                    row_for_param(
                        input_dict, input.test_param, group_values[input.test_param.name], other_values, prefix, step
                    )
                    current_case = input.find_current_case_from_state(group_values)
                    if current_case is not None:
                        try:
                            input_dict["inputs"] = do_inputs(
                                input.cases[current_case].inputs, group_values, new_prefix, step, other_values
                            )
                        except KeyError:
                            continue
                elif input.type == "section":
                    new_prefix = f"{prefix + input.name}|"
                    group_values = values[input.name]
                    input_dict["title"] = input.title
                    try:
                        input_dict["inputs"] = do_inputs(input.inputs, group_values, new_prefix, step, other_values)
                    except KeyError:
                        continue
                else:
                    row_for_param(
                        input_dict,
                        input,
                        # Use values.get so that unspecified param values don't blow up the display
                        values.get(input.name),
                        other_values,
                        prefix,
                        step,
                    )
                input_dicts.append(input_dict)
            return input_dicts

        module_injector = WorkflowModuleInjector(trans)
        module_injector.inject_all(workflow, ignore_tool_missing_exception=True, exact_tools=False, view_only=True)
        step_dicts = []
        for step in workflow.steps:
            step_dict = {}
            step_dict["order_index"] = step.order_index
            step_dict["type"] = step.type
            if step.annotations:
                step_dict["annotation"] = step.annotations[0].annotation
            try:
                module_injector.compute_runtime_state(step)
            except exceptions.ToolMissingException as e:
                step_dict["label"] = f"Unknown Tool with id '{e.tool_id}'"
                step_dicts.append(step_dict)
                continue
            if step.type == "tool":
                tool_id = step.effective_tool_id
                assert isinstance(step.module, ToolModule)
                tool = step.module.tool
                assert (
                    tool is not None
                ), f"Tool '{tool_id}' unexpectedly missing after successful runtime state computation"
                step_dict["tool_id"] = tool_id
                step_dict["tool_version"] = step.tool_version
                step_dict["label"] = step.label or tool.name
                step_dict["inputs"] = do_inputs(tool.inputs, step.state.inputs, "", step)
            elif step.type == "subworkflow":
                step_dict["label"] = step.label or (step.subworkflow.name if step.subworkflow else "Missing workflow.")
                errors = step.module.get_errors()
                if errors:
                    step_dict["errors"] = errors
                subworkflow_dict = self._workflow_to_dict_preview(trans, step.subworkflow)
                step_dict["inputs"] = subworkflow_dict["steps"]
            else:
                module = step.module
                step_dict["label"] = module.name
                step_dict["inputs"] = do_inputs(module.get_runtime_inputs(step), step.state.inputs, "", step)
            step_dicts.append(step_dict)
        return {
            "name": workflow.name,
            "steps": step_dicts,
        }

    def _workflow_resource_parameters(self, trans: ProvidesUserContext, stored, workflow):
        """Get workflow scheduling resource parameters for this user and workflow or None if not configured."""
        return self._resource_mapper_function(trans=trans, stored_workflow=stored, workflow=workflow)

    def _workflow_to_dict_editor(
        self,
        trans: ProvidesHistoryContext,
        stored: StoredWorkflow | None,
        workflow: Workflow,
        tooltip: bool = True,
        is_subworkflow: bool = False,
    ):
        # Pack workflow data into a dictionary and return
        data: dict[str, Any] = {}
        data["name"] = workflow.name
        data["steps"] = {}
        data["upgrade_messages"] = {}
        # parameters that had no stored value and got their tool default; informational, not upgrade problems
        data["filled_defaults"] = {}
        data["report"] = workflow.reports_config or {}
        data["license"] = workflow.license
        data["creator"] = workflow.creator_metadata
        data["readme"] = workflow.readme
        data["help"] = workflow.help
        data["logo_url"] = workflow.logo_url
        data["doi"] = workflow.doi
        data["is_based_on"] = workflow.is_based_on
        data["source_metadata"] = workflow.source_metadata
        data["annotation"] = self.get_item_annotation_str(trans.sa_session, trans.user, stored) or ""
        data["comments"] = [comment.to_dict() for comment in workflow.comments]
        if stored:
            # subworkflow may not have StoredWorkflow
            data["tags"] = stored.make_tag_string_list()

        output_label_index = set()
        input_step_types = set(workflow.input_step_types)
        # For each step, rebuild the form and encode the state
        for step in workflow.steps:
            # Load from database representation
            module = module_factory.from_workflow_step(trans, step, exact_tools=False, view_only=True)
            if not module:
                raise exceptions.MessageException(f"Unrecognized step type: {step.type}")
            # Load label from state of data input modules, necessary for backward compatibility
            self.__set_default_label(step, module, step.tool_inputs)
            # Fix any missing parameters
            upgrade_message_dict = module.check_and_update_state() or {}
            if module.filled_defaults:
                data["filled_defaults"][step.order_index] = module.filled_defaults
            version_changes = getattr(module, "version_changes", None)
            if version_changes:
                upgrade_message_dict[module.get_name()] = "\n".join(version_changes)
            if isinstance(module, ToolModule):
                # Show the step input defaults that replace the tool state at run time in the tool form.
                connected_input_names = {conn.input_name for conn in step.input_connections}
                module.show_step_input_defaults(step.input_defaults, connected_input_names)
            # Get user annotation.
            config_form = module.get_config_form(step=step)
            annotation_str = self.get_item_annotation_str(trans.sa_session, trans.user, step) or ""
            # Pack attributes into plain dictionary
            step_dict = {
                "id": step.order_index,
                "type": module.type,
                "label": module.label,
                "content_id": module.get_content_id(),
                "name": module.get_name(),
                "tool_state": module.get_tool_state(),
                "errors": module.get_errors(),
                "inputs": module.get_all_inputs(connectable_only=True),
                "outputs": module.get_all_outputs(),
                "config_form": config_form,
                "annotation": annotation_str,
                "post_job_actions": module.get_post_job_actions({}),
                "uuid": str(step.uuid) if step.uuid else None,
                "when": step.when_expression,
                "loop": step.loop,
                "workflow_outputs": [],
            }
            if step_in := step.step_in_dict():
                step_dict["in"] = step_in
            if tooltip:
                step_dict["tooltip"] = module.get_tooltip(static_path="/static")
            # Connections
            input_connections = step.input_connections
            input_connections_type = {}
            multiple_input = {}  # Boolean value indicating if this can be multiple
            if isinstance(module, ToolModule) and not module.tool:
                step_dict["tool_version"] = step.tool_version
            if isinstance(module, ToolModule) and module.tool:
                # Serialize tool version
                step_dict["tool_version"] = module.tool.version
                step_dict["tool_uuid"] = str(step.tool_uuid) if step.tool_uuid else None
                # Determine full (prefixed) names of valid input datasets
                data_input_names = {}

                def callback(input, prefixed_name, **kwargs):
                    if isinstance(input, DataToolParameter) or isinstance(input, DataCollectionToolParameter):
                        data_input_names[prefixed_name] = True  # noqa: B023
                        multiple_input[prefixed_name] = input.multiple  # noqa: B023
                        if isinstance(input, DataToolParameter):
                            input_connections_type[input.name] = "dataset"  # noqa: B023
                        if isinstance(input, DataCollectionToolParameter):
                            input_connections_type[input.name] = "dataset_collection"  # noqa: B023

                visit_input_values(module.tool.inputs, module.state.inputs, callback)
                # post_job_actions
                step_dict["post_job_actions"] = _step_pja_dict(step)

            if isinstance(module, PickValueModule):
                step_dict["post_job_actions"] = _step_pja_dict(step)

            # workflow outputs
            outputs = []
            output_label_duplicate = set()
            for output in step.unique_workflow_outputs:
                if output.workflow_step.type not in input_step_types:
                    output_label = output.label
                    output_name = output.output_name
                    output_uuid = str(output.uuid) if output.uuid else None
                    outputs.append({"output_name": output_name, "uuid": output_uuid, "label": output_label})
                    if output_label is not None:
                        if output_label in output_label_index:
                            if output_label not in output_label_duplicate:
                                output_label_duplicate.add(output_label)
                        else:
                            output_label_index.add(output_label)
            step_dict["workflow_outputs"] = outputs
            if len(output_label_duplicate) > 0:
                output_label_duplicate_string = ", ".join(output_label_duplicate)
                upgrade_message_dict["output_label_duplicate"] = (
                    f"Ignoring duplicate labels: {output_label_duplicate_string}."
                )
            if upgrade_message_dict:
                data["upgrade_messages"][step.order_index] = upgrade_message_dict

            # Encode input connections as dictionary
            input_conn_dict: model.InputConnDictType = {}
            for conn in input_connections:
                input_type = "dataset"
                if conn.input_name in input_connections_type:
                    input_type = input_connections_type[conn.input_name]
                conn_dict = dict(id=conn.output_step.order_index, output_name=conn.output_name, input_type=input_type)
                if conn.input_name in multiple_input:
                    if conn.input_name in input_conn_dict:
                        cast(list, input_conn_dict[conn.input_name]).append(conn_dict)
                    else:
                        input_conn_dict[conn.input_name] = [conn_dict]
                else:
                    input_conn_dict[conn.input_name] = conn_dict
            step_dict["input_connections"] = input_conn_dict

            # Position
            step_dict["position"] = step.position
            # Add to return value
            data["steps"][step.order_index] = step_dict
        if is_subworkflow:
            data["steps"] = self._resolve_collection_type(data["steps"])
        return data

    @staticmethod
    def get_step_map_over(current_step, steps):
        """
        Given a tool step and its input steps guess that maximum level of mapping over.
        All data outputs of a step need to be mapped over to this level.
        """
        max_map_over = ""
        for input_name, input_connections in current_step["input_connections"].items():
            if isinstance(input_connections, dict):
                # if input does not accept multiple inputs
                input_connections = [input_connections]
            for input_value in input_connections:
                current_data_input = None
                for current_input in current_step["inputs"]:
                    if current_input["name"] == input_name:
                        current_data_input = current_input
                        # we've got one of the tools' input data definitions
                        break
                if current_data_input is None:
                    log.info(f"failed to find input {input_name} for get_step_map_over")
                    continue
                input_step = steps[input_value["id"]]
                for input_step_data_output in input_step["outputs"]:
                    if input_step_data_output["name"] == input_value["output_name"]:
                        collection_type = input_step_data_output.get("collection_type")
                        # This is the defined incoming collection type, in reality there may be additional
                        # mapping over of the workflows' data input, but this should be taken care of by the workflow editor /
                        # outer workflow.
                        if collection_type:
                            if current_data_input.get("input_type") == "dataset" and current_data_input.get("multiple"):
                                # We reduce the innermost collection
                                if ":" in collection_type:
                                    # more than one layer of nesting and multiple="true" input,
                                    # we consume the innermost collection
                                    collection_type = ":".join(collection_type.rsplit(":")[:-1])
                                else:
                                    # We've reduced a list or a pair
                                    collection_type = None
                            elif current_data_input.get("input_type") == "dataset_collection":
                                current_collection_types = current_data_input["collection_types"]
                                if not current_collection_types:
                                    # Accepts any input dataset collection, no mapping
                                    collection_type = None
                                elif collection_type in current_collection_types:
                                    # incoming collection type is an exact match, no mapping over
                                    collection_type = None
                                else:
                                    outer_map_over = collection_type
                                    for accepted_collection_type in current_data_input["collection_types"]:
                                        # need to find the lowest level of mapping over,
                                        # for collection_type = 'list:list:list' and accepted_collection_type = ['list:list', 'list']
                                        # it'd be outer_map_over == 'list'
                                        if collection_type.endswith(accepted_collection_type):
                                            _outer_map_over = collection_type[: -(len(accepted_collection_type) + 1)]
                                            if len(_outer_map_over.split(":")) < len(outer_map_over.split(":")):
                                                outer_map_over = _outer_map_over
                                    collection_type = outer_map_over
                            # If there is mapping over, we're going to assume it is linked, everything else is (probably)
                            # too hard to display in the workflow editor. With this assumption we should be able to
                            # set the maximum mapping over level to the most deeply nested map_over
                            if collection_type and len(collection_type.split(":")) >= len(max_map_over.split(":")):
                                max_map_over = collection_type
        if max_map_over:
            return max_map_over
        return None

    def _resolve_collection_type(self, steps):
        """
        Fill in collection type for step outputs.
        This can either be via collection_type_source and / or "inherited" from the step's input.

        This information is only needed in the workflow editor.
        """
        for order_index in sorted(steps):
            step = steps[order_index]
            if step["type"] == "tool" and not step.get("errors"):
                map_over = self.get_step_map_over(step, steps)
                for step_data_output in step["outputs"]:
                    if step_data_output.get("collection_type_source") and step_data_output["collection_type"] is None:
                        collection_type_source = step_data_output["collection_type_source"]
                        for input_connection in step["input_connections"].get(collection_type_source, []):
                            input_step = steps[input_connection["id"]]
                            for input_step_data_output in input_step["outputs"]:
                                if input_step_data_output["name"] == input_connection["output_name"]:
                                    step_data_output["collection_type"] = input_step_data_output.get("collection_type")
                    if map_over:
                        collection_type = map_over
                        step_data_output["collection"] = True
                        if step_data_output.get("collection_type"):
                            collection_type = f"{map_over}:{step_data_output['collection_type']}"
                        step_data_output["collection_type"] = collection_type
        return steps

    def _workflow_to_dict_export(
        self,
        trans: ProvidesHistoryContext,
        workflow: Workflow,
        stored: StoredWorkflow | None = None,
        internal: bool = False,
        allow_upgrade: bool = False,
        preserve_external_subworkflow_links: bool = False,
    ) -> dict[str, Any]:
        """Export the workflow contents to a dictionary ready for JSON-ification and export.

        If internal, use content_ids instead subworkflow definitions.
        If `allow_upgrade`, the workflow and sub-workflows might use updated tool versions when refactoring.
        If `preserve_external_subworkflow_links`, subworkflow steps with source_metadata
        will emit content_source/content_id instead of embedding the full subworkflow.
        """
        annotation_str = ""
        tags_list = []
        annotation_owner = None
        if stored is not None:
            if stored.id:
                # if the active user doesn't have an annotation on the workflow, default to the owner's annotation.
                annotation_owner = stored.user
                annotation_str = (
                    self.get_item_annotation_str(trans.sa_session, trans.user, stored)
                    or self.get_item_annotation_str(trans.sa_session, annotation_owner, stored)
                    or ""
                )
                tags_list = stored.make_tag_string_list()
            else:
                # dry run with flushed workflow objects, just use the annotation
                annotations = stored.annotations
                if annotations and len(annotations) > 0:
                    annotation_str = util.unicodify(annotations[0].annotation)

        # Pack workflow data into a dictionary and return
        data: dict[str, Any] = {}
        data["a_galaxy_workflow"] = "true"  # Placeholder for identifying galaxy workflow
        data["format-version"] = "0.1"
        data["name"] = workflow.name
        data["annotation"] = annotation_str
        data["tags"] = tags_list
        if workflow.uuid is not None:
            data["uuid"] = str(workflow.uuid)
        steps: dict[int, dict[str, Any]] = {}
        data["steps"] = steps
        data["comments"] = [comment.to_dict() for comment in workflow.comments]
        if workflow.reports_config:
            data["report"] = workflow.reports_config
        if workflow.creator_metadata:
            data["creator"] = workflow.creator_metadata
        if workflow.license:
            data["license"] = workflow.license
        if workflow.source_metadata:
            data["source_metadata"] = workflow.source_metadata
        if workflow.readme is not None:
            data["readme"] = workflow.readme
        if workflow.help is not None:
            data["help"] = workflow.help
        if workflow.logo_url is not None:
            data["logo_url"] = workflow.logo_url
        if workflow.doi is not None:
            data["doi"] = workflow.doi
        if workflow.is_based_on:
            data["is_based_on"] = workflow.is_based_on

        # For each step, rebuild the form and encode the state
        for step in workflow.steps:
            # Load from database representation
            # An internal export is rebuilt into a workflow (refactoring), so it resolves tools
            # as saving does.
            module = module_factory.from_workflow_step(trans, step, view_only=not internal)
            if not module:
                raise exceptions.MessageException(f"Unrecognized step type: {step.type}")
            # Get user annotation if it exists, otherwise get owner annotation.
            annotation_str = self.get_item_annotation_str(trans.sa_session, trans.user, step) or ""
            if not annotation_str and annotation_owner:
                annotation_str = self.get_item_annotation_str(trans.sa_session, annotation_owner, step) or ""
            content_id = module.get_content_id() if allow_upgrade else step.content_id
            try:
                tool_state = module.get_export_state()
            except ValueError:
                # Fix state if necessary
                module.check_and_update_state()
                tool_state = module.get_export_state()

            # Step info
            step_dict = {
                "id": step.order_index,
                "type": module.type,
                "content_id": content_id,
                "tool_id": None,
                "tool_version": module.get_version() if allow_upgrade else step.tool_version,
                "name": module.get_name(),
                "tool_state": json.dumps(tool_state),
                "errors": module.get_errors(),
                "uuid": str(step.uuid),
                "label": step.label or None,
                "annotation": annotation_str,
                "when": step.when_expression,
            }
            if step.loop is not None:
                step_dict["loop"] = step.loop
            if step.type == "tool":
                step_dict["tool_id"] = content_id if allow_upgrade else step.effective_tool_id
                step_dict["tool_uuid"] = str(step.tool_uuid) if step.tool_uuid else None
            # Add tool shed repository information and post-job actions to step dict.
            if isinstance(module, ToolModule):
                if module.tool and module.tool.tool_shed:
                    step_dict["tool_shed_repository"] = {
                        "name": module.tool.repository_name,
                        "owner": module.tool.repository_owner,
                        "changeset_revision": module.tool.changeset_revision,
                        "tool_shed": module.tool.tool_shed,
                    }

                tool_representation = None
                dynamic_tool = step.dynamic_tool
                if dynamic_tool:
                    tool_representation = dynamic_tool.value
                    step_dict["tool_representation"] = tool_representation
                    if util.is_uuid(step_dict["content_id"]):
                        step_dict["content_id"] = None
                        step_dict["tool_id"] = None
                        step_dict["tool_uuid"] = None
                    elif step.user_defined_tool is not None and not internal:
                        # A user-defined tool's uuid only resolves for its owner on this server;
                        # a portable export carries the definition instead.
                        step_dict["tool_uuid"] = None

                step_dict["post_job_actions"] = _step_pja_dict(step)

            if isinstance(module, PickValueModule):
                step_dict["post_job_actions"] = _step_pja_dict(step)

            if module.type == "subworkflow" and not internal:
                del step_dict["errors"]
                del step_dict["tool_version"]
                del step_dict["tool_state"]
                subworkflow = step.subworkflow
                assert subworkflow is not None
                if preserve_external_subworkflow_links and subworkflow.source_metadata:
                    del step_dict["content_id"]
                    source_metadata = subworkflow.source_metadata
                    if "url" in source_metadata:
                        step_dict["content_source"] = "url"
                        step_dict["content_id"] = source_metadata["url"]
                    elif "trs_url" in source_metadata:
                        step_dict["content_source"] = "trs_url"
                        step_dict["content_id"] = source_metadata["trs_url"]
                else:
                    del step_dict["content_id"]
                    subworkflow_as_dict = self._workflow_to_dict_export(
                        trans,
                        workflow=subworkflow,
                        stored=None,
                        preserve_external_subworkflow_links=preserve_external_subworkflow_links,
                    )
                    step_dict["subworkflow"] = subworkflow_as_dict

            # Data inputs, legacy section not used anywhere within core
            input_dicts = []
            step_state = module.state.inputs or {}
            if module.type != "tool":
                name = step_state.get("name") or module.label
                if name:
                    input_dicts.append({"name": name, "description": annotation_str})
            for name, val in step_state.items():
                if isinstance(val, RuntimeValue) and not isinstance(val, ConnectedValue):
                    input_dicts.append({"name": name, "description": f"runtime parameter for tool {module.get_name()}"})
                elif isinstance(val, dict):
                    # Input type is described by a dict, e.g. indexed parameters.
                    for partval in val.values():
                        if isinstance(partval, RuntimeValue) and not isinstance(val, ConnectedValue):
                            input_dicts.append(
                                {"name": name, "description": f"runtime parameter for tool {module.get_name()}"}
                            )
            step_dict["inputs"] = input_dicts

            # User outputs
            workflow_outputs_dicts = []
            for workflow_output in step.unique_workflow_outputs:
                workflow_output_dict = dict(
                    output_name=workflow_output.output_name,
                    label=workflow_output.label,
                    uuid=str(workflow_output.uuid) if workflow_output.uuid is not None else None,
                )
                workflow_outputs_dicts.append(workflow_output_dict)
            step_dict["workflow_outputs"] = workflow_outputs_dicts

            # All step outputs
            step_dict["outputs"] = []
            if type(module) is ToolModule:
                for output in module.get_data_outputs():
                    step_dict["outputs"].append({"name": output["name"], "type": output["extensions"][0]})

            if step_in := step.step_in_dict():
                step_dict["in"] = step_in

            # Connections
            input_connections = step.input_connections
            if isinstance(module, ToolModule):
                # Determine full (prefixed) names of valid input datasets
                data_input_names = {}

                def callback(input, prefixed_name, **kwargs):
                    if isinstance(input, DataToolParameter) or isinstance(input, DataCollectionToolParameter):
                        data_input_names[prefixed_name] = True  # noqa: B023

                # FIXME: this updates modules silently right now; messages from updates should be provided.
                module.check_and_update_state()
                if module.tool:
                    # If the tool is installed we attempt to verify input values
                    # and connections, otherwise the last known state will be dumped without modifications.
                    visit_input_values(module.tool.inputs, module.state.inputs, callback)

            # Encode input connections as dictionary
            input_conn_dict: dict[str, list[dict[str, Any]]] = {}
            unique_input_names = {conn.input_name for conn in input_connections}
            for input_name in unique_input_names:
                input_conn_dicts = []
                for conn in input_connections:
                    if conn.input_name != input_name:
                        continue
                    input_conn = dict(id=conn.output_step.order_index, output_name=conn.output_name)
                    if conn.input_subworkflow_step is not None:
                        subworkflow_step_id = conn.input_subworkflow_step.order_index
                        input_conn["input_subworkflow_step_id"] = subworkflow_step_id

                    input_conn_dicts.append(input_conn)
                input_conn_dict[input_name] = input_conn_dicts

            # Preserve backward compatibility. Previously Galaxy
            # assumed input connections would be dictionaries not
            # lists of dictionaries, so replace any singleton list
            # with just the dictionary so that workflows exported from
            # newer Galaxy instances can be used with older Galaxy
            # instances if they do no include multiple input
            # tools. This should be removed at some point. Mirrored
            # hack in _workflow_from_raw_description should never be removed so
            # existing workflow exports continue to function.
            back_compat_input_conn_dict: model.InputConnDictType = {}
            for input_name, input_conn_list in dict(input_conn_dict).items():
                if len(input_conn_list) == 1:
                    back_compat_input_conn_dict[input_name] = input_conn_list[0]
                else:
                    back_compat_input_conn_dict[input_name] = input_conn_list
            step_dict["input_connections"] = back_compat_input_conn_dict
            # Position; a step never laid out has none, and older Galaxy reads a missing key but not null
            if step.position:
                step_dict["position"] = step.position
            # Add to return value
            steps[step.order_index] = step_dict
        return data

    def _workflow_to_dict_instance(
        self, trans: ProvidesAppContext, stored: StoredWorkflow, workflow: Workflow, legacy: bool = True
    ) -> dict[str, Any]:
        encode = self.app.security.encode_id
        sa_session = self.app.model.context
        item = stored.to_dict(view="element")
        item["name"] = workflow.name
        assert trans.url_builder
        item["url"] = trans.url_builder("workflow", id=encode(stored.id))
        item["owner"] = stored.user.username
        item["email_hash"] = md5_hash_str(stored.user.email)
        item["slug"] = stored.slug
        inputs = {}
        for step in workflow.input_steps:
            step_type = step.type
            step_label = step.label or step.tool_inputs and step.tool_inputs.get("name")
            if step_label:
                label = step_label
            elif step_type == "data_input":
                label = "Input Dataset"
            elif step_type == "data_collection_input":
                label = "Input Dataset Collection"
            elif step_type == "parameter_input":
                label = "Input Parameter"
            else:
                raise ValueError(f"Invalid step_type {step_type}")
            if legacy:
                index = step.id
            else:
                index = step.order_index
            step_uuid = str(step.uuid) if step.uuid else None
            inputs[index] = {"label": label, "value": "", "uuid": step_uuid}
        item["inputs"] = inputs
        item["annotation"] = self.get_item_annotation_str(sa_session, stored.user, stored)
        item["license"] = workflow.license
        item["creator"] = workflow.creator_metadata
        item["source_metadata"] = workflow.source_metadata
        item["readme"] = workflow.readme
        item["help"] = workflow.help
        item["logo_url"] = workflow.logo_url
        item["doi"] = workflow.doi
        item["is_based_on"] = workflow.is_based_on

        steps = {}
        steps_to_order_index = {}
        for step in workflow.steps:
            steps_to_order_index[step.id] = step.order_index
        for step in workflow.steps:
            step_id = step.id if legacy else step.order_index
            step_type = step.type
            step_dict = {
                "id": step_id,
                "type": step_type,
                "tool_id": step.effective_tool_id,
                "tool_uuid": str(step.tool_uuid) if step.tool_uuid else None,
                "tool_version": step.tool_version,
                "annotation": self.get_item_annotation_str(sa_session, stored.user, step),
                "tool_inputs": step.tool_inputs,
                "input_steps": {},
                "when": step.when_expression,
                "loop": step.loop,
            }

            if step_type == "subworkflow":
                del step_dict["tool_id"]
                del step_dict["tool_version"]
                del step_dict["tool_inputs"]
                assert step.subworkflow is not None
                step_dict["workflow_id"] = step.subworkflow.id

            for conn in step.input_connections:
                step_id = step.id if legacy else step.order_index
                source_id = conn.output_step_id
                source_step = source_id if legacy else steps_to_order_index[source_id]
                step_dict["input_steps"][conn.input_name] = {
                    "source_step": source_step,
                    "step_output": conn.output_name,
                }

            steps[step_id] = step_dict

        item["steps"] = steps
        return item

    def __walk_step_dicts(self, data):
        """Walk over the supplied step dictionaries and return them in a way
        designed to preserve step order when possible.
        """
        supplied_steps = data["steps"]
        # Try to iterate through imported workflow in such a way as to
        # preserve step order.
        step_indices = list(supplied_steps.keys())
        try:
            step_indices = sorted(step_indices, key=int)
        except ValueError:
            # to defensive, were these ever or will they ever not be integers?
            pass

        discovered_labels = set()
        discovered_uuids = set()

        discovered_output_labels = set()
        discovered_output_uuids = set()

        # First pass to build step objects and populate basic values
        for step_index in step_indices:
            step_dict = supplied_steps[step_index]
            uuid = step_dict.get("uuid", None)
            if uuid and uuid != "None":
                if not util.is_valid_uuid_v4(uuid):
                    raise exceptions.ObjectAttributeInvalidException(f"Invalid step UUID4 '{uuid}' in request.")
                if uuid in discovered_uuids:
                    raise exceptions.DuplicatedIdentifierException(f"Duplicate step UUID '{uuid}' in request.")
                discovered_uuids.add(uuid)
            label = step_dict.get("label", None)
            if label:
                if label in discovered_labels:
                    raise exceptions.DuplicatedIdentifierException(f"Duplicated step label '{label}' in request.")
                discovered_labels.add(label)

            if "workflow_outputs" in step_dict:
                outputs = step_dict["workflow_outputs"]
                # outputs may be list of name (deprecated legacy behavior)
                # or dictionary of names to {uuid: <uuid>, label: <label>}
                if isinstance(outputs, dict):
                    for output_name in outputs:
                        output_dict = outputs[output_name]
                        output_label = output_dict.get("label", None)
                        if output_label:
                            if label in discovered_output_labels:
                                raise exceptions.DuplicatedIdentifierException(
                                    f"Duplicated workflow output label '{label}' in request."
                                )
                            discovered_output_labels.add(label)

                        output_uuid = step_dict.get("output_uuid", None)
                        if output_uuid:
                            if output_uuid in discovered_output_uuids:
                                raise exceptions.DuplicatedIdentifierException(
                                    f"Duplicate workflow output UUID '{output_uuid}' in request."
                                )
                            discovered_output_uuids.add(uuid)

            yield step_dict

    def __load_subworkflows(
        self,
        trans: ProvidesHistoryContext,
        step_dict,
        subworkflow_id_map,
        workflow_state_resolution_options: "WorkflowCreateOptions | WorkflowUpdateOptions",
        dry_run=False,
        resolving_urls: frozenset[str] = frozenset(),
    ):
        step_type = step_dict.get("type", None)
        if step_type == "subworkflow":
            subworkflow = self.__load_subworkflow_from_step_dict(
                trans,
                step_dict,
                subworkflow_id_map,
                workflow_state_resolution_options,
                dry_run=dry_run,
                resolving_urls=resolving_urls,
            )
            step_dict["subworkflow"] = subworkflow

    def __module_from_dict(
        self,
        trans: ProvidesHistoryContext,
        steps: list[model.WorkflowStep],
        steps_by_external_id: dict[str, model.WorkflowStep],
        step_dict,
        **kwds,
    ) -> tuple[WorkflowModule, model.WorkflowStep]:
        """Create a WorkflowStep model object and corresponding module
        representing type-specific functionality from the incoming dictionary.
        """
        if "id" not in step_dict:
            raise exceptions.ObjectAttributeMissingException("Workflow step is missing required 'id' attribute.")
        dry_run = kwds.get("dry_run", False)
        step = model.WorkflowStep()
        step.position = step_dict.get("position")
        if step_dict.get("uuid", None) and step_dict["uuid"] != "None":
            step.uuid = step_dict["uuid"]
        if "label" in step_dict:
            step.label = step_dict["label"]

        module = module_factory.from_dict(trans, step_dict, detached=dry_run, **kwds)
        connected_input_names = [name for name, conns in step_dict.get("input_connections", {}).items() if conns]
        if connected_input_names and isinstance(module, ToolModule) and module.tool:
            # Descriptions may carry no state for connected inputs (e.g. format2 `in:`), which
            # recovering state fills with RuntimeValue - mark them connected before saving.
            module.add_dummy_datasets(connections=[ConnectedInputName(name) for name in connected_input_names])
        self.__set_default_label(step, module, step_dict.get("tool_state"))
        module.save_to_step(step, detached=dry_run)

        if annotation := step_dict.get("annotation"):
            annotation = sanitize_html(annotation)
            sa_session = None if dry_run else trans.sa_session
            self.add_item_annotation(sa_session, trans.get_user(), step, annotation)

        # Stick this in the step temporarily
        DictConnection: TypeAlias = dict[str, int | str]
        temp_input_connections: dict[str, list[DictConnection] | DictConnection] = step_dict.get(
            "input_connections", {}
        )
        step.temp_input_connections = temp_input_connections  # type: ignore[assignment]

        # Create the model class for the step
        steps.append(step)
        external_id = step_dict["id"]
        steps_by_external_id[external_id] = step
        step.order_index = external_id
        if "workflow_outputs" in step_dict:
            workflow_outputs = step_dict["workflow_outputs"]
            found_output_names = set()
            for workflow_output in workflow_outputs:
                # Allow workflow outputs as list of output_names for backward compatibility.
                if not isinstance(workflow_output, dict):
                    workflow_output = {"output_name": workflow_output}
                output_name = workflow_output["output_name"]
                if output_name in found_output_names:
                    raise exceptions.ObjectAttributeInvalidException(
                        f"Duplicate workflow outputs with name [{output_name}] found."
                    )
                if not output_name:
                    raise exceptions.ObjectAttributeInvalidException("Workflow output with empty name encountered.")
                found_output_names.add(output_name)
                uuid = workflow_output.get("uuid", None)
                label = workflow_output.get("label", None)
                m = step.create_or_update_workflow_output(
                    output_name=output_name,
                    uuid=uuid,
                    label=label,
                )
                if not dry_run:
                    trans.sa_session.add(m)

        if "in" in step_dict:
            changed_in_form: set[str] = set()
            if kwds.get("from_tool_form") and isinstance(module, ToolModule):
                # The editor's tool form shows these defaults, a value the user changed there replaces them.
                defaults = {name: d["default"] for name, d in step_dict["in"].items() if "default" in d}
                changed_in_form = module.step_input_defaults_changed_in_form(
                    defaults, step_dict.get("input_connections") or {}
                )
            for input_name, input_dict in step_dict["in"].items():
                if input_name in changed_in_form:
                    continue
                # This is just a bug in gxformat? I think the input
                # defaults should be called input to match the input modules's
                # input parameter name.
                if input_name == "default":
                    input_name = "input"
                step_input = step.get_or_add_input(input_name)
                NO_DEFAULT_DEFINED = object()
                default = input_dict.get("default", NO_DEFAULT_DEFINED)
                if default is not NO_DEFAULT_DEFINED:
                    step_input.default_value = default
                    step_input.default_value_set = True
                if (value_from := input_dict.get("value_from")) is not None:
                    _check_step_input_value_from(module, step, input_name)
                    step_input.value_from = value_from

        if "when" in step_dict:
            step.when_expression = step_dict["when"]
        if step_dict.get("loop") is not None:
            check_loops_enabled(trans.app.config.enable_beta_workflow_loop)
            step.loop = parse_loop(step_dict["loop"]).model_dump(mode="json", exclude_none=True)
        if dry_run:
            # expunging doesn't cascade to the step's children, which may have followed it
            # into the session (e.g. a subworkflow step's workflow outputs)
            for obj in [step, *step.workflow_outputs, *step.inputs, *step.post_job_actions]:
                if obj in trans.sa_session:
                    trans.sa_session.expunge(obj)

        return module, step

    def __load_subworkflow_from_step_dict(
        self,
        trans: ProvidesHistoryContext,
        step_dict,
        subworkflow_id_map,
        workflow_state_resolution_options: "WorkflowCreateOptions | WorkflowUpdateOptions",
        dry_run=False,
        resolving_urls: frozenset[str] = frozenset(),
    ):
        embedded_subworkflow = step_dict.get("subworkflow", None)
        subworkflow_id = step_dict.get("content_id", None)
        content_source = step_dict.get("content_source", None)
        has_trs_id = step_dict.get("trs_tool_id") and step_dict.get("trs_version_id")

        if embedded_subworkflow and (subworkflow_id or content_source or has_trs_id):
            raise exceptions.RequestParameterInvalidException(
                "Subworkflow step defines both an embedded subworkflow and an external reference, only one may be specified."
            )

        if not embedded_subworkflow and not subworkflow_id and not has_trs_id:
            raise exceptions.RequestParameterInvalidException(
                "Subworkflow step must define either subworkflow, content_id, or trs_tool_id + trs_version_id."
            )

        if embedded_subworkflow:
            assert not dry_run
            subworkflow = self.__build_embedded_subworkflow(
                trans, embedded_subworkflow, workflow_state_resolution_options, resolving_urls=resolving_urls
            )
        elif content_source == "url":
            assert not dry_run
            assert subworkflow_id, "content_id is required when content_source is 'url'"
            subworkflow = self.__build_subworkflow_from_url(trans, subworkflow_id, resolving_urls)
        elif content_source == "trs_url":
            assert not dry_run
            assert subworkflow_id, "content_id is required when content_source is 'trs_url'"
            subworkflow = self.__build_subworkflow_from_trs_url(trans, subworkflow_id, resolving_urls)
        elif content_source == "trs_id" or (not content_source and has_trs_id):
            assert not dry_run
            subworkflow = self.__build_subworkflow_from_trs_id(trans, step_dict, resolving_urls)
        elif subworkflow_id and subworkflow_id_map is not None and subworkflow_id.startswith(("#", "$")):
            assert not dry_run
            # Interpret content_id as a workflow local thing.
            subworkflow = subworkflow_id_map[subworkflow_id[1:]]
        elif subworkflow_id and not content_source and self._is_url(subworkflow_id):
            # Fallback URL detection for gxformat2 run: "url" (no content_source set)
            assert not dry_run
            if self.trs_proxy._match_url(subworkflow_id):
                subworkflow = self.__build_subworkflow_from_trs_url(trans, subworkflow_id, resolving_urls)
            else:
                subworkflow = self.__build_subworkflow_from_url(trans, subworkflow_id, resolving_urls)
        elif subworkflow_id:
            subworkflow = self.app.workflow_manager.get_owned_workflow(trans, subworkflow_id)
        else:
            raise exceptions.RequestParameterInvalidException(
                "Subworkflow step must define either subworkflow, content_id, or trs_tool_id + trs_version_id."
            )

        return subworkflow

    @staticmethod
    def _is_url(value: str) -> bool:
        return value.startswith(("http://", "https://", "base64://"))

    def __validate_subworkflow_url(self, trans: ProvidesHistoryContext, url: str) -> None:
        if not self._is_url(url):
            raise exceptions.RequestParameterInvalidException(f"'{url}' is not an http or https URL.")
        validate_uri_access(url, trans.user_is_admin, trans.app.config.fetch_url_allowlist_ips)

    def __build_subworkflow_from_url(
        self,
        trans: ProvidesHistoryContext,
        url: str,
        resolving_urls: frozenset[str],
    ) -> model.Workflow:
        if url in resolving_urls:
            raise exceptions.RequestParameterInvalidException(f"Circular subworkflow reference detected for URL: {url}")
        if len(resolving_urls) >= MAX_SUBWORKFLOW_URL_DEPTH:
            raise exceptions.RequestParameterInvalidException(
                f"Maximum subworkflow URL resolution depth ({MAX_SUBWORKFLOW_URL_DEPTH}) exceeded"
            )
        self.__validate_subworkflow_url(trans, url)
        workflow_content = stream_url_to_str(url, file_sources=trans.app.file_sources)
        return self.__build_subworkflow_from_url_content(trans, url, yaml.safe_load(workflow_content), resolving_urls)

    def __build_subworkflow_from_url_content(
        self,
        trans: ProvidesHistoryContext,
        url: str,
        as_dict: dict[str, Any],
        resolving_urls: frozenset[str],
    ) -> model.Workflow:
        try:
            raw_workflow_description = self.normalize_workflow_format(trans, as_dict)
        except ValidationError as e:
            raise exceptions.RequestParameterInvalidException(
                f"The file at '{url}' is not a valid Galaxy workflow: {e.errors()[0]['msg']}"
            )
        created_workflow = self.build_workflow_from_raw_description(
            trans,
            raw_workflow_description,
            WorkflowCreateOptions(archive_source=url),
            hidden=True,
            is_subworkflow=True,
            resolving_urls=resolving_urls | {url},
        )
        return created_workflow.workflow

    def __build_subworkflow_from_trs_url(
        self,
        trans: ProvidesHistoryContext,
        trs_url: str,
        resolving_urls: frozenset[str],
    ) -> model.Workflow:
        if trs_url in resolving_urls:
            raise exceptions.RequestParameterInvalidException(
                f"Circular subworkflow reference detected for TRS URL: {trs_url}"
            )
        if len(resolving_urls) >= MAX_SUBWORKFLOW_URL_DEPTH:
            raise exceptions.RequestParameterInvalidException(
                f"Maximum subworkflow URL resolution depth ({MAX_SUBWORKFLOW_URL_DEPTH}) exceeded"
            )
        _, trs_tool_id, trs_version_id = self.trs_proxy.get_trs_id_and_version_from_trs_url(trs_url=trs_url)
        data = self.trs_proxy.get_version_from_trs_url(trs_url)
        as_dict = yaml.safe_load(data)
        raw_workflow_description = self.normalize_workflow_format(trans, as_dict)
        created_workflow = self.build_workflow_from_raw_description(
            trans,
            raw_workflow_description,
            WorkflowCreateOptions(
                archive_source="trs_url",
                trs_tool_id=trs_tool_id,
                trs_version_id=trs_version_id,
                trs_url=trs_url,
            ),
            hidden=True,
            is_subworkflow=True,
            resolving_urls=resolving_urls | {trs_url},
        )
        return created_workflow.workflow

    def __build_subworkflow_from_trs_id(
        self,
        trans: ProvidesHistoryContext,
        step_dict: dict,
        resolving_urls: frozenset[str],
    ) -> model.Workflow:
        trs_server = step_dict.get("trs_server")
        trs_tool_id = step_dict.get("trs_tool_id")
        trs_version_id = step_dict.get("trs_version_id")
        if not trs_tool_id or not trs_version_id:
            raise exceptions.RequestParameterInvalidException(
                "trs_tool_id and trs_version_id are required for TRS ID subworkflow references."
            )
        if trs_server:
            server = self.trs_proxy.get_server(trs_server)
            trs_url = server.get_trs_url(trs_tool_id, trs_version_id)
        else:
            raise exceptions.RequestParameterInvalidException(
                "trs_server is required for TRS ID subworkflow references."
            )
        return self.__build_subworkflow_from_trs_url(trans, trs_url, resolving_urls)

    def __build_embedded_subworkflow(
        self,
        trans: ProvidesHistoryContext,
        data,
        workflow_state_resolution_options: "WorkflowCreateOptions | WorkflowUpdateOptions",
        resolving_urls: frozenset[str] = frozenset(),
    ) -> model.Workflow:
        raw_workflow_description = self.ensure_raw_description(data)
        if isinstance(workflow_state_resolution_options, WorkflowCreateOptions):
            workflow_create_options = workflow_state_resolution_options
        else:
            workflow_create_options = WorkflowCreateOptions(
                fill_defaults=workflow_state_resolution_options.fill_defaults,
                from_tool_form=workflow_state_resolution_options.from_tool_form,
                exact_tools=workflow_state_resolution_options.exact_tools,
            )
        subworkflow = self.build_workflow_from_raw_description(
            trans,
            raw_workflow_description,
            workflow_create_options,
            hidden=True,
            is_subworkflow=True,
            resolving_urls=resolving_urls,
        ).workflow
        return subworkflow

    def __connect_workflow_steps(self, steps: list[model.WorkflowStep], steps_by_external_id, dry_run: bool) -> None:
        """Second pass to deal with connections between steps.

        Create workflow connection objects using externally specified ids
        using during creation or update.
        """
        for step in steps:
            # Input connections
            if step.temp_input_connections:  # populated by __module_from_dict
                for input_name, conn_list in step.temp_input_connections.items():  # type: ignore[unreachable]
                    if not conn_list:
                        continue
                    if not isinstance(conn_list, list):  # Older style singleton connection
                        conn_list = [conn_list]

                    for conn_dict in conn_list:
                        if "output_name" not in conn_dict or "id" not in conn_dict:
                            template = "Invalid connection [%s] - must be dict with output_name and id fields."
                            message = template % conn_dict
                            raise exceptions.MalformedContents(message)
                        external_id = conn_dict["id"]
                        if external_id not in steps_by_external_id:
                            raise exceptions.MalformedContents(
                                f"Invalid connection. Failed to find input step id {external_id}"
                            )
                        output_step = steps_by_external_id[external_id]

                        output_name = conn_dict["output_name"]
                        input_subworkflow_step_index = conn_dict.get("input_subworkflow_step_id", None)

                        if dry_run:
                            input_subworkflow_step_index = None
                        step.add_connection(input_name, output_name, output_step, input_subworkflow_step_index)

            step.temp_input_connections = None

    def __set_default_label(self, step, module, state):
        """Previously data input modules had a `name` attribute to rename individual steps. Here, this value is transferred
        to the actual `label` attribute which is available for all module types, unique, and mapped to its own database column.
        """
        if not module.label and module.type in ["data_input", "data_collection_input"]:
            new_state = safe_loads(state) or {}
            default_label = new_state.get("name")
            if default_label and util.unicodify(default_label).lower() not in [
                "input dataset",
                "input dataset collection",
            ]:
                step.label = module.label = default_label

    def do_refactor(
        self,
        trans: ProvidesHistoryContext,
        stored_workflow: StoredWorkflow,
        refactor_request: RefactorRequest,
        upgrading: frozenset[int] = frozenset(),
    ) -> tuple[Workflow, list[RefactorActionExecution], bool]:
        """Apply supplied actions to either the latest version of the workflow or a specific version to build a new version."""
        # Get the workflow version to refactor (latest or specific version)
        workflow = stored_workflow.get_internal_version(refactor_request.version)

        # Without allow_upgrade, so pending load-time tool substitutions count as changes.
        source_dict = self._refactor_comparison_dict(trans, workflow, stored_workflow)
        # A copy, so the executor's in-place edits don't reach the source version's
        # steps through shared JSON columns (e.g. position).
        as_dict = copy.deepcopy(
            self._workflow_to_dict_export(
                trans, workflow=workflow, stored=stored_workflow, internal=True, allow_upgrade=True
            )
        )
        raw_workflow_description = self.normalize_workflow_format(trans, as_dict)
        workflow_update_options = WorkflowUpdateOptions(
            fill_defaults=False,
            allow_missing_tools=True,
            dry_run=refactor_request.dry_run,
        )

        module_injector = WorkflowModuleInjector(trans, allow_tool_state_corrections=True)
        # The executor uses its workflow's steps as scratch space (e.g. upgrades set
        # tool_version / subworkflow on them), so give it a detached build, not the source.
        scratch_workflow = self._build_detached(
            trans, stored_workflow, raw_workflow_description, workflow_update_options
        )
        refactor_executor = WorkflowRefactorExecutor(
            raw_workflow_description, scratch_workflow, module_injector, upgrading=upgrading | {stored_workflow.id}
        )
        action_executions = refactor_executor.refactor(refactor_request)

        # Export a build like the source, so both sides of the comparison come from the same code.
        dry_run_workflow = self._build_detached(
            trans, stored_workflow, raw_workflow_description, workflow_update_options
        )
        # A dry run of a recursive upgrade can't point the description at the nested upgrades it
        # didn't save, so the executor reports them separately.
        changed = (
            refactor_executor.nested_changes
            or self._refactor_comparison_dict(trans, dry_run_workflow, dry_run_workflow.stored_workflow) != source_dict
        )
        # A recursive upgrade only switches sub-workflow versions, so pending tool substitutions alone save nothing.
        if upgrading and not (refactor_executor.nested_changes or refactor_executor.subworkflow_steps_changed):
            changed = False
        if refactor_request.dry_run:
            return dry_run_workflow, action_executions, changed
        # Refactoring an older version always saves, making it the latest version again.
        if not changed and workflow is stored_workflow.latest_workflow:
            return workflow, action_executions, changed
        refactored_workflow, errors = self.update_workflow_from_raw_description(
            trans,
            stored_workflow,
            raw_workflow_description,
            workflow_update_options,
        )
        # errors could be three things:
        # - we allow missing tools so it won't be that.
        # - might have cycles or might have state validation issues, but it still saved...
        #   so this is really more of a warning - we disregard it the other two places
        #   it is used also. These same messages will appear in the dictified version we
        #   we send back anyway
        return refactored_workflow, action_executions, changed

    def _build_detached(
        self,
        trans: ProvidesHistoryContext,
        stored_workflow: StoredWorkflow,
        raw_workflow_description: RawWorkflowDescription,
        workflow_update_options: WorkflowUpdateOptions,
    ) -> Workflow:
        # From a copy, since built steps share JSON values (e.g. position) with their description.
        workflow, _ = self.update_workflow_from_raw_description(
            trans,
            stored_workflow,
            RawWorkflowDescription(
                copy.deepcopy(raw_workflow_description.as_dict), raw_workflow_description.workflow_path
            ),
            workflow_update_options.model_copy(update={"dry_run": True}),
        )
        return workflow

    def _refactor_comparison_dict(
        self, trans: ProvidesHistoryContext, workflow: Workflow, stored: StoredWorkflow
    ) -> dict[str, Any]:
        as_dict = self._workflow_to_dict_export(trans, workflow=workflow, stored=stored, internal=True)
        # tags belong to the stored workflow - refactoring doesn't change them and a dry
        # run build's detached stored workflow doesn't export them; builds only get
        # source_metadata when importing from a URL or TRS; each build gets a new uuid
        as_dict.pop("tags", None)
        as_dict.pop("source_metadata", None)
        as_dict.pop("uuid", None)
        return copy.deepcopy(as_dict)

    def refactor(
        self, trans: ProvidesHistoryContext, stored_workflow: StoredWorkflow, refactor_request: RefactorRequest
    ):
        """Apply ``refactor_request`` in one transaction: a dry run or a failed refactor saves nothing."""
        undo: list[Callable[[], None]] = []
        try:
            with deferred_commits() as undo:
                refactored_workflow, action_executions, changed = self.do_refactor(
                    trans, stored_workflow, refactor_request
                )
                response = RefactorResponse(
                    action_executions=action_executions,
                    workflow=self.workflow_to_dict(
                        trans, refactored_workflow.stored_workflow, style=refactor_request.style
                    ),
                    dry_run=refactor_request.dry_run,
                    changed=changed,
                )
        except BaseException:
            rollback(trans.sa_session, undo)
            raise
        if refactor_request.dry_run:
            rollback(trans.sa_session, undo)
        else:
            trans.sa_session.commit()
        return response

    def resolve_subworkflow_upgrade(
        self,
        trans: ProvidesHistoryContext,
        current: Workflow,
        action: UpgradeSubworkflowAction,
        dry_run: bool = False,
        follow_trs_releases: bool = True,
    ) -> SubworkflowUpgradeTarget:
        """The workflow version an ``upgrade_subworkflow`` action moves a step using ``current`` to.

        Without a target the step moves to the newest version of its stored workflow, or, with
        ``follow_trs_releases``, to a newer TRS release of a sub-workflow imported from a TRS server.
        """
        workflow_manager = self.app.workflow_manager
        version = action.version
        trs_version_id = action.trs_version_id
        if action.content_id is not None:
            return self.replacement_subworkflow(
                trans, current, workflow_manager.get_accessible_workflow(trans, action.content_id), dry_run
            )
        if action.stored_workflow_id is not None:
            replacement = workflow_manager.get_stored_accessible_workflow(trans, action.stored_workflow_id)
            return self.replacement_subworkflow(trans, current, replacement.get_internal_version(version), dry_run)
        owner = current.top_level_stored_workflow.user
        if action.url is not None:
            url = action.url.strip()
            if self.trs_proxy._match_url(url):
                server, trs_tool_id, url_trs_version_id = self.trs_proxy.get_trs_id_and_version_from_trs_url(
                    trs_url=url
                )
                return SubworkflowUpgradeTarget(
                    self.get_or_import_trs_workflow(trans, owner, server, trs_tool_id, url_trs_version_id)
                )
            return SubworkflowUpgradeTarget(self.get_or_import_url_workflow(trans, owner, url))
        if action.trs_tool_id is not None:
            assert action.trs_server is not None and trs_version_id is not None
            server = self.trs_proxy.get_server(action.trs_server)
            return SubworkflowUpgradeTarget(
                self.get_or_import_trs_workflow(trans, owner, server, action.trs_tool_id, trs_version_id)
            )
        stored_workflow = current.stored_workflow or workflow_manager.attach_stored_workflow(trans, current)
        if version is not None:
            return SubworkflowUpgradeTarget(stored_workflow.get_internal_version(version))
        if trs_version_id is not None:
            trs_source = self.subworkflow_trs_source(current)
            if trs_source is None:
                raise exceptions.RequestParameterInvalidException(
                    "A TRS version was requested for a sub-workflow that was not imported from a TRS server."
                )
            server, trs_tool_id, current_trs_version_id = trs_source
            if trs_version_id == current_trs_version_id:
                return SubworkflowUpgradeTarget(current)
            return SubworkflowUpgradeTarget(
                self.get_or_import_trs_workflow(trans, owner, server, trs_tool_id, trs_version_id)
            )
        latest_workflow = stored_workflow.latest_workflow
        # Newer local versions of an imported workflow take precedence over newer TRS releases.
        if latest_workflow.id != current.id:
            return SubworkflowUpgradeTarget(latest_workflow)
        if not follow_trs_releases:
            return SubworkflowUpgradeTarget(current)
        return self.__newest_trs_release(trans, owner, current)

    def __newest_trs_release(
        self, trans: ProvidesHistoryContext, owner: User, current: Workflow
    ) -> SubworkflowUpgradeTarget:
        """The newer TRS release ``current`` can move to, else ``current``, with a warning if TRS couldn't be used."""
        current_trs_version_id = (current.source_metadata or {}).get("trs_version_id")
        try:
            trs_source = self.subworkflow_trs_source(current)
            if trs_source is None:
                return SubworkflowUpgradeTarget(current)
            server, trs_tool_id, current_trs_version_id = trs_source
            upgrade_version_id = trs_upgrade_version_id(server.get_sorted_versions(trs_tool_id), current_trs_version_id)
            if upgrade_version_id is None:
                return SubworkflowUpgradeTarget(current)
            return SubworkflowUpgradeTarget(
                self.get_or_import_trs_workflow(trans, owner, server, trs_tool_id, upgrade_version_id)
            )
        except exceptions.ItemOwnershipException:
            raise
        except exceptions.MessageException as e:
            return SubworkflowUpgradeTarget(
                current,
                warning=f"Kept TRS version {current_trs_version_id}, a newer one could not be retrieved: {e.err_msg}",
            )

    def replacement_subworkflow(
        self, trans: ProvidesHistoryContext, current: Workflow, replacement: Workflow, dry_run: bool
    ) -> SubworkflowUpgradeTarget:
        """``replacement`` if the owner of the step's workflow owns it, else a hidden copy of it for that owner.

        A step can only use a workflow its owner owns. A dry run reads ``replacement`` in place.
        """
        owner = current.top_level_stored_workflow.user
        replacement_stored_workflow = replacement.top_level_stored_workflow
        if replacement_stored_workflow.deleted:
            raise exceptions.ItemDeletionException(f"Workflow '{replacement.name}' has been deleted.")
        if replacement_stored_workflow.user == owner:
            return SubworkflowUpgradeTarget(replacement)
        self.__require_owner(
            trans, owner, "Only the owner of this workflow can replace a sub-workflow with another user's workflow."
        )
        if dry_run:
            return SubworkflowUpgradeTarget(replacement, copied=True)
        copied_workflow = self.app.workflow_manager.copy_workflow_for_user(owner, replacement)
        copied_workflow.stored_workflow = StoredWorkflow(
            user=owner, name=copied_workflow.name, workflow=copied_workflow, hidden=True
        )
        # Flushed so the step can reference its id.
        trans.sa_session.add(copied_workflow.stored_workflow)
        trans.sa_session.flush()
        return SubworkflowUpgradeTarget(copied_workflow, copied=True)

    def subworkflow_trs_source(self, workflow: Workflow) -> tuple[TrsServer, str, str] | None:
        """The TRS server, tool id and version ``workflow`` was imported from, if it came from a TRS server."""
        source_metadata = workflow.source_metadata or {}
        trs_tool_id = source_metadata.get("trs_tool_id")
        trs_version_id = source_metadata.get("trs_version_id")
        if not trs_tool_id or not trs_version_id:
            return None
        if trs_url := source_metadata.get("trs_url"):
            server, _, _ = self.trs_proxy.get_trs_id_and_version_from_trs_url(trs_url=trs_url)
        elif trs_server := source_metadata.get("trs_server"):
            server = self.trs_proxy.get_server(trs_server)
        else:
            return None
        return server, trs_tool_id, trs_version_id

    @staticmethod
    def __require_owner(trans: ProvidesHistoryContext, owner: User, message: str) -> None:
        # A copy or import belongs to whoever makes it, and the owner couldn't use a step pointing at it.
        if trans.user != owner:
            raise exceptions.ItemOwnershipException(message)

    def get_or_import_trs_workflow(
        self, trans: ProvidesHistoryContext, owner: User, server: TrsServer, trs_tool_id: str, trs_version_id: str
    ) -> Workflow:
        """The owner's copy of a TRS version, imported as a hidden workflow if there is none yet."""
        trs_url = server.get_trs_url(trs_tool_id, trs_version_id)
        stored_workflow = self.get_workflow_by_trs_id_and_version(
            trs_id=trs_tool_id, trs_version=trs_version_id, user_id=owner.id, trs_url=trs_url
        )
        if stored_workflow:
            return stored_workflow.latest_workflow
        self.__require_owner(
            trans, owner, "Only the owner of this workflow can import a new TRS version of its sub-workflow."
        )
        return self.__build_subworkflow_from_trs_url(trans, trs_url, frozenset())

    def get_or_import_url_workflow(self, trans: ProvidesHistoryContext, owner: User, url: str) -> Workflow:
        """The owner's import of the workflow file at ``url``, made as a hidden workflow unless this content has one.

        A URL can serve new content over time, e.g. a branch on GitHub, so an import is reused only
        for the same URL and content.
        """
        url = github_raw_file_url(url)
        self.__validate_subworkflow_url(trans, url)
        try:
            workflow_content = stream_url_to_str(url, file_sources=trans.app.file_sources)
        except Exception as e:
            raise exceptions.RequestParameterInvalidException(f"Failed to open URL '{url}'.") from e
        content_sha256 = hashlib.sha256(workflow_content.encode("utf-8")).hexdigest()
        sa_session = trans.sa_session
        imported_statement = (
            select(StoredWorkflow)
            .join(Workflow, Workflow.id == StoredWorkflow.latest_workflow_id)
            .where(
                StoredWorkflow.user_id == owner.id,
                StoredWorkflow.deleted == false(),
                to_json(sa_session, Workflow.source_metadata, ["url"]) == url,
                to_json(sa_session, Workflow.source_metadata, ["content_sha256"]) == content_sha256,
            )
            .order_by(StoredWorkflow.id.desc())
            .limit(1)
        )
        if imported := sa_session.execute(imported_statement).scalar():
            return imported.latest_workflow
        self.__require_owner(trans, owner, "Only the owner of this workflow can import a sub-workflow into it.")
        try:
            as_dict = yaml.safe_load(workflow_content)
        except yaml.YAMLError:
            as_dict = None
        if not isinstance(as_dict, dict) or not {"steps", "$graph"} & as_dict.keys():
            raise exceptions.RequestParameterInvalidException(f"The file at '{url}' is not a Galaxy workflow.")
        workflow = self.__build_subworkflow_from_url_content(trans, url, as_dict, frozenset())
        workflow.source_metadata = {**(workflow.source_metadata or {}), "content_sha256": content_sha256}
        commit_unless_deferred(sa_session)
        return workflow

    def upgrade_nested_subworkflows(
        self, trans: ProvidesHistoryContext, workflow: Workflow, dry_run: bool, upgrading: frozenset[int]
    ) -> tuple[Workflow, list[RefactorActionExecution], bool]:
        """Upgrade the sub-workflow steps of ``workflow`` recursively, saving a new version if anything changes.

        Returns the upgraded workflow, a detached build of it for a dry run, along with the action
        executions and whether anything changed. Workflows imported from a URL or a TRS server stay
        as published, and an older version stays as it is, since saving it would make it the newest.
        ``upgrading`` holds the stored workflows the recursion is inside of, which no step may switch to.
        """
        stored_workflow = workflow.stored_workflow
        actions = [
            UpgradeSubworkflowAction(
                action_type="upgrade_subworkflow",
                step=StepReferenceByOrderIndex(order_index=step.order_index),
                recursive=True,
            )
            for step in workflow.steps
            if step.type == "subworkflow"
        ]
        if (
            not actions
            or workflow.source_metadata
            or stored_workflow is None
            or stored_workflow.latest_workflow.id != workflow.id
        ):
            return workflow, [], False
        self.app.workflow_manager.check_security(trans, stored_workflow, check_ownership=True)
        return self.do_refactor(
            trans, stored_workflow, RefactorRequest(actions=actions, dry_run=dry_run), upgrading=upgrading
        )

    def subworkflow_versions(self, stored_workflow: StoredWorkflow, workflow: Workflow) -> SubworkflowVersionsResponse:
        """The versions a sub-workflow step using ``workflow``, a version of ``stored_workflow``, can switch to."""
        response = SubworkflowVersionsResponse(
            workflow_id=workflow.id,
            stored_workflow_id=stored_workflow.id,
            current_version=stored_workflow.version_of(workflow),
            versions=[
                SubworkflowStoredVersion(version=i, workflow_id=w.id, update_time=w.update_time, steps=len(w.steps))
                for i, w in enumerate(reversed(stored_workflow.workflows))
            ],
        )
        try:
            trs_source = self.subworkflow_trs_source(workflow)
            if trs_source is not None:
                server, trs_tool_id, current_trs_version_id = trs_source
                response.trs_tool_id = trs_tool_id
                response.trs_version_id = current_trs_version_id
                sorted_versions = server.get_sorted_versions(trs_tool_id)
                response.trs_versions = [
                    SubworkflowTrsVersion(trs_version_id=trs_version_id(v), name=v.get("name") or trs_version_id(v))
                    for v in sorted_versions
                ]
                response.trs_upgrade_version_id = trs_upgrade_version_id(sorted_versions, current_trs_version_id)
        except exceptions.MessageException as e:
            response.trs_error = e.err_msg
        return response

    def get_all_tools(self, workflow):
        tools = []
        for step in workflow.steps:
            if step.type == "tool":
                if tool_id := step.effective_tool_id:
                    if {
                        "tool_id": tool_id,
                        "tool_version": step.tool_version,
                        "tool_uuid": str(step.tool_uuid) if step.tool_uuid else None,
                    } not in tools:
                        tools.append(
                            {
                                "tool_id": tool_id,
                                "tool_version": step.tool_version,
                                "tool_uuid": str(step.tool_uuid) if step.tool_uuid else None,
                            }
                        )
            elif step.type == "subworkflow":
                for tool in self.get_all_tools(step.subworkflow):
                    if tool not in tools:
                        tools.append(tool)
        return tools

    def get_or_create_workflow_from_trs(
        self,
        trans: ProvidesHistoryContext,
        trs_url: str | None,
        trs_id: str | None = None,
        trs_version: str | None = None,
        trs_server: str | None = None,
    ):
        user_id = trans.user and trans.user.id
        assert user_id, "Cannot create workflow for anonymous user"
        if not trs_url:
            assert trs_server and trs_id and trs_version, "trs_url or trs_server, trs_version and trs_id must be passed"
            server = self.trs_proxy.get_server(trs_server)
            trs_url = server.get_trs_url(trs_id, trs_version)
        else:
            _, trs_id, trs_version = self.trs_proxy.get_trs_id_and_version_from_trs_url(trs_url=trs_url)
        assert trs_id and trs_version and trs_url

        workflow = self.get_workflow_by_trs_id_and_version(trs_id=trs_id, trs_version=trs_version, user_id=user_id)
        if not workflow:
            workflow = self.create_workflow_from_trs_url(trans, trs_url, trs_server)
        return workflow

    def create_workflow_from_trs_url(
        self, trans: ProvidesHistoryContext, trs_url: str, trs_server: str | None = None
    ) -> StoredWorkflow:
        _, trs_tool_id, trs_version_id = self.trs_proxy.get_trs_id_and_version_from_trs_url(trs_url=trs_url)
        data = self.trs_proxy.get_version_from_trs_url(trs_url)
        as_dict = yaml.safe_load(data)
        raw_workflow_description = self.normalize_workflow_format(trans, as_dict)
        created_workflow = self.build_workflow_from_raw_description(
            trans,
            raw_workflow_description,
            WorkflowCreateOptions(
                trs_tool_id=trs_tool_id,
                trs_version_id=trs_version_id,
                trs_url=trs_url,
                trs_server=trs_server,
                archive_source="trs_url",
            ),
        )
        return created_workflow.stored_workflow

    def get_or_create_workflow_from_url(self, trans: ProvidesHistoryContext, url: str) -> StoredWorkflow:
        """Fetch and import a workflow from an arbitrary URL.

        Supports various URL schemes including http://, https://, and base64://.
        """
        user_id = trans.user and trans.user.id
        assert user_id, "Cannot create workflow for anonymous user"

        # Fetch the workflow content from the URL
        file_sources = trans.app.file_sources
        workflow_content = stream_url_to_str(url, file_sources=file_sources)

        # Parse the workflow content
        as_dict = yaml.safe_load(workflow_content)
        raw_workflow_description = self.normalize_workflow_format(trans, as_dict)

        # Create the workflow
        created_workflow = self.build_workflow_from_raw_description(
            trans,
            raw_workflow_description,
            WorkflowCreateOptions(
                archive_source="url",
            ),
        )
        return created_workflow.stored_workflow

    def get_workflow_by_trs_id_and_version(
        self, trs_id: str, trs_version: str, user_id: int | None = None, trs_url: str | None = None
    ) -> model.StoredWorkflow | None:
        sa_session = self.app.model.session

        stmnt = (
            select(model.StoredWorkflow)
            .join(model.Workflow, model.Workflow.id == model.StoredWorkflow.latest_workflow_id)
            .filter(
                and_(
                    model.StoredWorkflow.deleted == false(),
                    to_json(sa_session, model.Workflow.source_metadata, ["trs_tool_id"]) == trs_id,
                    to_json(sa_session, model.Workflow.source_metadata, ["trs_version_id"]) == trs_version,
                )
            )
        )
        if trs_url:
            stmnt = stmnt.filter(to_json(sa_session, model.Workflow.source_metadata, ["trs_url"]) == trs_url)
        if user_id:
            stmnt = stmnt.filter(
                model.StoredWorkflow.user_id == user_id,
            )
        else:
            stmnt = stmnt.filter(model.StoredWorkflow.importable == true())
        return sa_session.execute(stmnt.order_by(model.StoredWorkflow.id.desc()).limit(1)).scalar()


def safe_wraps(v: Any, nxt: SerializerFunctionWrapHandler) -> Any:
    try:
        return nxt(v)
    except Exception:
        return safe_dumps(v)


class RefactorResponse(BaseModel):
    action_executions: list[RefactorActionExecution]
    workflow: Annotated[dict, WrapSerializer(safe_wraps, when_used="json")]
    dry_run: bool
    changed: bool = Field(
        ...,
        description=(
            "Whether the actions changed the refactored version. A refactor of the latest version "
            "that changes nothing saves no new version; refactoring an older version always saves one."
        ),
    )


# Workflow update options but with some different defaults - we allow creating
# workflows with missing tools by default but not updating.
class WorkflowCreateOptions(WorkflowStateResolutionOptions):
    import_tools: bool = False

    publish: bool = False
    # true or false, effectively defaults to ``publish`` if None/unset
    importable: bool | None = None

    # following are install options, only used if import_tools is true
    install_repository_dependencies: bool = False
    install_resolver_dependencies: bool = False
    install_tool_dependencies: bool = False
    new_tool_panel_section_label: str = ""
    tool_panel_section_id: str = ""
    tool_panel_section_mapping: dict = {}
    shed_tool_conf: str | None = None

    # for workflows imported by archive source
    archive_source: str | None = None
    trs_tool_id: str | None = None
    trs_version_id: str | None = None
    trs_server: str | None = None
    trs_url: str | None = None

    @property
    def is_importable(self):
        # if self.importable is None, use self.publish that has a default.
        if self.importable is None:
            return self.publish
        else:
            return self.importable

    @property
    def install_options(self):
        return {
            "install_repository_dependencies": self.install_repository_dependencies,
            "install_resolver_dependencies": self.install_resolver_dependencies,
            "install_tool_dependencies": self.install_tool_dependencies,
            "new_tool_panel_section_label": self.new_tool_panel_section_label,
            "tool_panel_section_id": self.tool_panel_section_id,
            "tool_panel_section_mapping": self.tool_panel_section_mapping,
            "shed_tool_conf": self.shed_tool_conf,
        }


class MissingToolsException(exceptions.MessageException):
    def __init__(self, workflow, errors):
        self.workflow = workflow
        self.errors = errors


def _get_stored_workflow(session, workflow_uuid, workflow_id, by_stored_id):
    stmt = select(StoredWorkflow)
    if workflow_uuid is not None:
        stmt = stmt.where(StoredWorkflow.id == Workflow.stored_workflow_id).where(Workflow.uuid == workflow_uuid)
    else:
        if by_stored_id:
            stmt = stmt.where(StoredWorkflow.id == workflow_id)
        else:
            stmt = stmt.where(StoredWorkflow.id == Workflow.stored_workflow_id).where(Workflow.id == workflow_id)
    stmt = stmt.options(
        joinedload(StoredWorkflow.annotations),
        joinedload(StoredWorkflow.tags),
        subqueryload(StoredWorkflow.latest_workflow).joinedload(Workflow.steps).joinedload("*"),
    ).limit(1)
    return session.scalars(stmt).first()


def _get_invocation(session, invocation_id):
    stmt = select(WorkflowInvocation)
    stmt = stmt.where(WorkflowInvocation.id == invocation_id).limit(1)
    return session.scalars(stmt).first()


def get_count(session, statement):
    stmt = select(func.count()).select_from(statement.subquery())
    return session.scalar(stmt)
