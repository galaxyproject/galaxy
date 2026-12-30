"""
Manager and Serializer for HDAs.

HistoryDatasetAssociations (HDAs) are datasets contained or created in a
history.
"""

import gettext
import logging
import os
from collections import defaultdict
from typing import (
    Any,
    TYPE_CHECKING,
)
from urllib.parse import quote_plus

from sqlalchemy import (
    and_,
    asc,
    desc,
    exists,
    false,
    func,
    nulls_first,
    nulls_last,
    select,
    true,
)
from sqlalchemy.orm import (
    selectinload,
    Session,
)
from sqlalchemy.orm.session import object_session

from galaxy import (
    datatypes,
    exceptions,
    model,
)
from galaxy.files import ProvidesFileSourcesUserContext
from galaxy.managers import (
    annotatable,
    base,
    datasets,
    lddas,
    secured,
    taggable,
    users,
)
from galaxy.managers.context import (
    ProvidesAppContext,
    ProvidesHistoryContext,
    ProvidesUserContext,
)
from galaxy.model import (
    HistoryDatasetAssociation,
    HistoryDatasetCollectionAssociation,
    Job,
    JobStateHistory,
    JobToOutputDatasetAssociation,
)
from galaxy.model.deferred import materializer_factory
from galaxy.model.dereference import (
    derefence_collection_to_model,
    dereference_to_model,
)
from galaxy.schema.schema import DatasetSourceType
from galaxy.schema.storage_cleaner import (
    CleanableItemsSummary,
    StorageItemCleanupError,
    StorageItemsCleanupResult,
    StoredItem,
    StoredItemOrderBy,
)
from galaxy.schema.tasks import (
    MaterializeDatasetInstanceTaskRequest,
    PurgeDatasetsTaskRequest,
)
from galaxy.structured_app import (
    MinimalManagerApp,
    StructuredApp,
)
from galaxy.tool_util_models.parameters import (
    DataRequestCollectionUri,
    DataRequestUri,
    FileRequestUri,
)
from galaxy.util.compression_utils import get_fileobj
from galaxy.work.context import (
    SessionRequestContext,
    WorkRequestContext,
)

if TYPE_CHECKING:
    from galaxy.model import LibraryDatasetDatasetAssociation

log = logging.getLogger(__name__)


class HistoryDatasetAssociationNoHistoryException(Exception):
    pass


class HDAManager(
    datasets.DatasetAssociationManager[HistoryDatasetAssociation],
    secured.OwnableManagerMixin[HistoryDatasetAssociation],
    annotatable.AnnotatableManagerMixin,
):
    """
    Interface/service object for interacting with HDAs.
    """

    model_class = HistoryDatasetAssociation
    foreign_key_name = "history_dataset_association"

    tag_assoc = model.HistoryDatasetAssociationTagAssociation
    annotation_assoc = model.HistoryDatasetAssociationAnnotationAssociation
    app: MinimalManagerApp

    # TODO: move what makes sense into DatasetManager
    # TODO: which of these are common with LDDAs and can be pushed down into DatasetAssociationManager?

    def __init__(
        self,
        app: MinimalManagerApp,
        user_manager: users.UserManager,
        ldda_manager: lddas.LDDAManager,
    ):
        """
        Set up and initialize other managers needed by hdas.
        """
        super().__init__(app)
        self.user_manager = user_manager
        self.ldda_manager = ldda_manager

    def get_owned_ids(self, object_ids, history=None):
        """Get owned IDs."""
        filters = [self.model_class.table.c.id.in_(object_ids), self.model_class.table.c.history_id == history.id]
        return self.list(filters=filters)

    # .... security and permissions
    def is_owner(self, item, user: model.User | None, current_history=None, **kwargs: Any) -> bool:
        """
        Use history to see if current user owns HDA.
        """
        if not isinstance(item, HistoryDatasetAssociation):
            raise TypeError('"item" must be of type HistoryDatasetAssociation.')
        if self.user_manager.is_admin(user, trans=kwargs.get("trans", None)):
            return True
        history = item.history
        if history is None:
            raise HistoryDatasetAssociationNoHistoryException
        # allow anonymous user to access current history
        # TODO: some dup here with historyManager.is_owner but prevents circ import
        # TODO: awkward kwarg (which is my new band name); this may not belong here - move to controller?
        if self.user_manager.is_anonymous(user):
            return current_history is not None and history == current_history
        return history.user == user

    # .... create and copy
    def create(
        self, flush: bool = True, history=None, dataset=None, *args: Any, **kwargs: Any
    ) -> HistoryDatasetAssociation:
        """
        Create a new hda optionally passing in it's history and dataset.

        ..note: to explicitly set hid to `None` you must pass in `hid=None`, otherwise
        it will be automatically set.
        """
        if not dataset:
            kwargs["create_dataset"] = True
        hda = HistoryDatasetAssociation(history=history, dataset=dataset, sa_session=self.app.model.context, **kwargs)

        if history:
            history.add_dataset(hda, set_hid=("hid" not in kwargs))
        # TODO:?? some internal sanity check here (or maybe in add_dataset) to make sure hids are not duped?

        self.session().add(hda)
        if flush:
            session = self.session()
            session.commit()
        return hda

    def materialize(
        self, request: MaterializeDatasetInstanceTaskRequest, session: Session, in_place: bool = False
    ) -> bool:
        request_user = request.user
        assert request_user.user_id
        user = self.user_manager.by_id(request_user.user_id)
        user_context = ProvidesFileSourcesUserContext(WorkRequestContext(app=self.app, user=user))
        materializer = materializer_factory(
            True,  # attached...
            object_store=self.app.object_store,
            file_sources=self.app.file_sources,
            sa_session=session,
            user_context=user_context,
            datatypes_registry=self.app.datatypes_registry,
        )
        if request.source == DatasetSourceType.hda:
            dataset_instance: HistoryDatasetAssociation | LibraryDatasetDatasetAssociation = self.get_accessible(
                request.content, user
            )
        else:
            dataset_instance = self.ldda_manager.get_accessible(request.content, user)
        history = self.app.history_manager.by_id(request.history_id)
        new_hda = materializer.ensure_materialized(dataset_instance, target_history=history, in_place=in_place)
        if not in_place:
            history.add_dataset(new_hda, set_hid=True)
        else:
            new_hda.set_total_size()
        session.commit()
        return new_hda.is_ok

    def copy(
        self, item: Any, history=None, hide_copy: bool = False, flush: bool = True, **kwargs: Any
    ) -> HistoryDatasetAssociation:
        """
        Copy hda, including annotation and tags, add to history and return the given HDA.
        """
        if not isinstance(item, HistoryDatasetAssociation):
            raise TypeError()
        hda = item
        copy = hda.copy(
            parent_id=kwargs.get("parent_id"),
            copy_hid=False,
            copy_tags=hda.tags,
            flush=False,
        )
        if hide_copy:
            copy.visible = False
        if history:
            history.stage_addition(copy)
            # A copy of the user's own dataset is free, skip looking it up
            if hda.user is not history.user:
                history.charge_added_datasets([copy])

        # The copy shares the dataset, whose size isn't final until its job finishes
        if copy.dataset.state not in model.Dataset.uncharged_states:
            copy.set_size()

        original_annotation = self.annotation(hda)
        self.annotate(copy, original_annotation, user=hda.user, flush=False)
        if flush:
            if history:
                history.add_pending_items()
            session = object_session(copy)
            assert session
            session.commit()

        return copy

    # .... deletion and purging
    def purge(self, item, flush=True, *, cleanup_event_id: int | None = None, **kwargs):
        """
        Purge this HDA and the dataset underlying it, in a Celery task if those are enabled.

        See ``DatasetManager.purge`` for ``cleanup_event_id``.
        """
        preserve_owner_update_time = kwargs.get("preserve_owner_update_time", False)
        if self.app.config.enable_celery_tasks:
            from galaxy.celery.tasks import purge_hda

            user = kwargs.get("user")
            # Callers that discard the returned task pass store_task_result=False,
            # so the worker skips writing a result nobody polls.
            return purge_hda.apply_async(
                kwargs=dict(
                    hda_id=item.id,
                    task_user_id=getattr(user, "id", None),
                    preserve_owner_update_time=preserve_owner_update_time,
                    cleanup_event_id=cleanup_event_id,
                ),
                ignore_result=not kwargs.get("store_task_result", True),
            )
        else:
            self._purge(
                item,
                flush=flush,
                preserve_owner_update_time=preserve_owner_update_time,
                cleanup_event_id=cleanup_event_id,
            )

    def _purge(
        self,
        hda: HistoryDatasetAssociation,
        flush: bool = True,
        preserve_owner_update_time: bool = False,
        cleanup_event_id: int | None = None,
    ):
        """
        Purge this HDA and the dataset underlying it.
        """
        # super().purge() checks this too, but only after the usage has been decreased
        self.dataset_manager.error_unless_dataset_purge_allowed(cleanup_event_id=cleanup_event_id)
        user = hda.history.user if hda.history is not None else None
        self.mark_purged(user, [hda], preserve_owner_update_time=preserve_owner_update_time)
        super().purge(hda, flush=flush, cleanup_event_id=cleanup_event_id)
        assert hda.dataset
        remove_files = self.dataset_manager.removes_files(hda.dataset, cleanup_event_id)
        hda.dataset.purge_metadata_files(user=user, remove_files=remove_files)
        if flush:
            self.session().commit()

    def mark_purged(self, user: model.User | None, hdas, preserve_owner_update_time: bool = False):
        """
        Mark the HDAs purged and decrease the user's disk usage in one transaction, so a concurrent disk usage
        recalculation sees both changes or neither. Their files are not removed, purge() does that.

        Outputs of jobs that haven't finished are skipped, they aren't charged until their job finishes and
        purge() handles them.
        """
        hdas = [hda for hda in hdas if not hda.purged and hda.dataset.state not in model.Dataset.uncharged_states]
        if not hdas:
            return
        if user:
            freed_sizes = user.sole_dataset_sizes(hdas)
            user.adjust_disk_usage_for_datasets(freed_sizes, -1, preserve_update_time=preserve_owner_update_time)
        for hda in hdas:
            hda.deleted = True
            hda.purged = True
        self.session().commit()

    # .... states
    def error_if_uploading(self, hda):
        """
        Raise error if HDA is still uploading.
        """
        # TODO: may be better added to an overridden get_accessible
        if hda.state == model.Dataset.states.UPLOAD:
            raise exceptions.Conflict("Please wait until this dataset finishes uploading")
        return hda

    def has_been_resubmitted(self, hda):
        """
        Return True if the hda's job was resubmitted at any point.
        """
        stmt = select(
            exists()
            .where(JobToOutputDatasetAssociation.dataset_id == hda.id)
            .where(JobStateHistory.job_id == JobToOutputDatasetAssociation.job_id)
            .where(JobStateHistory.state == Job.states.RESUBMITTED)
        )
        return self.session().scalar(stmt)

    def data_conversion_status(self, hda):
        """
        Returns a message if an hda is not ready to be used in visualization.
        """
        # this is a weird syntax and return val
        if not hda:
            return self.model_class.conversion_messages.NO_DATA
        if hda.state == model.Job.states.ERROR:
            return self.model_class.conversion_messages.ERROR
        if hda.state != model.Job.states.OK:
            return self.model_class.conversion_messages.PENDING
        return None

    # .... data
    # TODO: to data provider or Text datatype directly
    def text_data(self, hda, preview=True):
        """
        Get data from text file, truncating if necessary.
        """
        truncated = False
        hda_data = None
        # For now, cannot get data from non-text datasets.
        if not isinstance(hda.datatype, datatypes.data.Text):
            return truncated, hda_data
        file_path = hda.get_file_name()
        if not os.path.exists(file_path):
            return truncated, hda_data

        return self.text_data_truncated(file_path, preview=preview)

    def text_data_truncated(self, file_path, preview=True):
        # 1 MB
        MAX_PEEK_SIZE = 1000000
        truncated = preview and os.stat(file_path).st_size > MAX_PEEK_SIZE
        with get_fileobj(file_path) as fh:
            try:
                hda_data = fh.read(MAX_PEEK_SIZE)
            except UnicodeDecodeError:
                raise exceptions.RequestParameterInvalidException("Cannot generate text preview for dataset.")
        return truncated, hda_data

    # .... annotatable
    def annotation(self, hda):
        # override to scope to history owner
        return self._user_annotation(hda, hda.user)

    def _set_permissions(self, trans: ProvidesUserContext, hda, role_ids_dict):
        # The user associated the DATASET_ACCESS permission on the dataset with 1 or more roles.  We
        # need to ensure that they did not associate roles that would cause accessibility problems.
        security_agent = trans.app.security_agent
        permissions, in_roles, error, message = security_agent.derive_roles_from_access(
            trans, hda.dataset.id, "root", **role_ids_dict
        )
        if error:
            # Keep the original role associations for the DATASET_ACCESS permission on the dataset.
            access_action = security_agent.get_action(security_agent.permitted_actions.DATASET_ACCESS.action)
            permissions[access_action] = hda.dataset.get_access_roles(security_agent)
            trans.sa_session.refresh(hda.dataset)
            raise exceptions.RequestParameterInvalidException(message)
        else:
            error = security_agent.set_all_dataset_permissions(hda.dataset, permissions)
            trans.sa_session.refresh(hda.dataset)
            if error:
                raise exceptions.RequestParameterInvalidException(error)


def dereference_input_to_hda(
    trans: ProvidesHistoryContext,
    data_request: DataRequestUri | FileRequestUri,
    history: model.History,
) -> HistoryDatasetAssociation:
    permissions = trans.app.security_agent.history_get_default_permissions(history)
    hda = dereference_to_model(trans.sa_session, trans.user, history, data_request)
    assert hda.dataset is not None
    trans.app.security_agent.set_all_dataset_permissions(hda.dataset, permissions, new=True, flush=False)
    trans.sa_session.commit()
    return hda


def dereference_input_to_hdca(
    trans: ProvidesHistoryContext,
    data_request: DataRequestCollectionUri,
    history: model.History,
) -> HistoryDatasetCollectionAssociation:
    permissions = trans.app.security_agent.history_get_default_permissions(history)
    hdca = derefence_collection_to_model(trans.sa_session, trans.user, history, data_request)
    for hda in hdca.dataset_instances:
        trans.app.security_agent.set_all_dataset_permissions(hda.dataset, permissions, new=True, flush=False)
    return hdca


class HDAStorageCleanerManager(base.StorageCleanerManager):
    def __init__(self, hda_manager: HDAManager, dataset_manager: datasets.DatasetManager):
        self.hda_manager = hda_manager
        self.dataset_manager = dataset_manager
        self.sort_map = {
            StoredItemOrderBy.NAME_ASC: asc(HistoryDatasetAssociation.name),
            StoredItemOrderBy.NAME_DSC: desc(HistoryDatasetAssociation.name),
            StoredItemOrderBy.SIZE_ASC: nulls_first(asc(model.Dataset.total_size)),
            StoredItemOrderBy.SIZE_DSC: nulls_last(desc(model.Dataset.total_size)),
            StoredItemOrderBy.UPDATE_TIME_ASC: asc(HistoryDatasetAssociation.update_time),
            StoredItemOrderBy.UPDATE_TIME_DSC: desc(HistoryDatasetAssociation.update_time),
        }

    def get_discarded_summary(self, user: model.User) -> CleanableItemsSummary:
        stmt = (
            select(func.sum(model.Dataset.total_size), func.count(HistoryDatasetAssociation.id))
            .select_from(HistoryDatasetAssociation)
            .join(model.Dataset, HistoryDatasetAssociation.table.c.dataset_id == model.Dataset.id)
            .join(model.History, HistoryDatasetAssociation.table.c.history_id == model.History.id)
            .where(
                and_(
                    HistoryDatasetAssociation.deleted == true(),
                    HistoryDatasetAssociation.purged == false(),
                    model.History.user_id == user.id,
                )
            )
        )
        result = self.hda_manager.session().execute(stmt).fetchone()
        assert result
        total_size = 0 if result[0] is None else result[0]
        return CleanableItemsSummary(total_size=total_size, total_items=result[1])

    def get_discarded(
        self,
        user: model.User,
        offset: int | None,
        limit: int | None,
        order: StoredItemOrderBy | None,
    ) -> list[StoredItem]:
        stmt = (
            select(
                HistoryDatasetAssociation.id,
                HistoryDatasetAssociation.name,
                HistoryDatasetAssociation.update_time,
                model.Dataset.total_size,
            )
            .select_from(HistoryDatasetAssociation)
            .join(model.Dataset, HistoryDatasetAssociation.table.c.dataset_id == model.Dataset.id)
            .join(model.History, HistoryDatasetAssociation.table.c.history_id == model.History.id)
            .where(
                and_(
                    HistoryDatasetAssociation.deleted == true(),
                    HistoryDatasetAssociation.purged == false(),
                    model.History.user_id == user.id,
                )
            )
        )
        if offset:
            stmt = stmt.offset(offset)
        if limit:
            stmt = stmt.limit(limit)
        if order:
            stmt = stmt.order_by(self.sort_map[order])
        result = self.hda_manager.session().execute(stmt)
        discarded = [
            StoredItem(id=row.id, name=row.name, type="dataset", size=row.total_size or 0, update_time=row.update_time)
            for row in result
        ]
        return discarded

    def cleanup_items(self, user: model.User, item_ids: set[int]) -> StorageItemsCleanupResult:
        success_item_count = 0
        total_free_bytes = 0
        errors: list[StorageItemCleanupError] = []
        dataset_ids_to_remove: set[int] = set()
        hdas_to_purge: list[HistoryDatasetAssociation] = []

        # Load the items in one go, rather than one item at a time
        stmt = (
            select(HistoryDatasetAssociation)
            .where(HistoryDatasetAssociation.id.in_(item_ids))
            .options(
                selectinload(HistoryDatasetAssociation.history).selectinload(model.History.user),
                selectinload(HistoryDatasetAssociation.dataset),
            )
        )
        hdas_by_id = {hda.id: hda for hda in self.hda_manager.session().scalars(stmt)}

        for hda_id in item_ids:
            try:
                if hda_id not in hdas_by_id:
                    raise exceptions.ObjectNotFound("HistoryDatasetAssociation not found")
                hdas_to_purge.append(self.hda_manager.error_unless_owner(hdas_by_id[hda_id], user))
            except Exception as e:
                errors.append(StorageItemCleanupError(item_id=hda_id, error=str(e)))

        if hdas_to_purge:
            session = self.hda_manager.session()
            # An admin can clean up other users' datasets, the usage to decrease is their owners'
            hdas_by_owner: dict[model.User, list[HistoryDatasetAssociation]] = defaultdict(list)
            for hda in hdas_to_purge:
                if (owner := hda.user) is not None:
                    hdas_by_owner[owner].append(hda)
            # Lock the owners' rows in the order of their ids, as job finish does. The flush writes the default
            # quota source's usage now, other quota sources lock the row as they are adjusted.
            for owner in sorted(hdas_by_owner, key=lambda owner: owner.id):
                freed_sizes = owner.sole_dataset_sizes(hdas_by_owner[owner])
                owner.adjust_disk_usage_for_datasets(freed_sizes, -1)
                session.flush([owner])
                total_free_bytes += sum(freed_sizes.values())
            for hda in hdas_to_purge:
                hda.deleted = True
                hda.purged = True
                assert hda.dataset is not None
                dataset_ids_to_remove.add(hda.dataset.id)
            success_item_count = len(hdas_to_purge)
            session.commit()

        self._request_full_delete_all(dataset_ids_to_remove, user)

        return StorageItemsCleanupResult(
            total_item_count=len(item_ids),
            success_item_count=success_item_count,
            total_free_bytes=total_free_bytes,
            errors=errors,
        )

    def _request_full_delete_all(self, dataset_ids_to_remove: set[int], user: model.User | None):
        use_tasks = self.dataset_manager.app.config.enable_celery_tasks
        request = PurgeDatasetsTaskRequest(dataset_ids=list(dataset_ids_to_remove))
        if use_tasks:
            from galaxy.celery.tasks import purge_datasets

            purge_datasets.delay(request=request, task_user_id=getattr(user, "id", None))
        else:
            self.dataset_manager.purge_datasets(request, user=user)


class HDASerializer(  # datasets._UnflattenedMetadataDatasetAssociationSerializer,
    datasets.DatasetAssociationSerializer[HDAManager],
    taggable.TaggableSerializerMixin,
    annotatable.AnnotatableSerializerMixin,
):
    model_manager_class = HDAManager
    app: StructuredApp

    def __init__(self, app: StructuredApp):
        super().__init__(app)
        self.hda_manager = self.manager

        self.default_view = "summary"
        self.add_view(
            "summary",
            [
                "id",
                "type_id",
                "name",
                "history_id",
                "hid",
                "history_content_type",
                "dataset_id",
                "genome_build",
                "state",
                "extension",
                "deleted",
                "purged",
                "visible",
                "tags",
                "type",
                "url",
                "create_time",
                "update_time",
                "object_store_id",
                "quota_source_label",
            ],
        )
        self.add_view(
            "detailed",
            [
                "model_class",
                "history_id",
                "hid",
                # why include if model_class is there?
                "hda_ldda",
                "copied_from_ldda_id",
                # TODO: accessible needs to go away
                "accessible",
                # remapped
                "misc_info",
                "misc_blurb",
                "file_ext",
                "file_size",
                "resubmitted",
                "metadata",
                "meta_files",
                "data_type",
                "peek",
                "creating_job",
                "rerunnable",
                "uuid",
                "permissions",
                "file_name",
                "display_apps",
                "display_types",
                "validated_state",
                "validated_state_message",
                # 'url',
                "download_url",
                "annotation",
                "api_type",
                "created_from_basename",
                "hashes",
                "sources",
                "drs_id",
            ],
            include_keys_from="summary",
        )

        self.add_view(
            "extended",
            [
                "tool_version",
                "parent_id",
                "designation",
            ],
            include_keys_from="detailed",
        )

        # keyset returned to create show a dataset where the owner has no access
        self.add_view(
            "inaccessible",
            ["accessible", "id", "name", "history_id", "hid", "history_content_type", "state", "deleted", "visible"],
        )

    def add_serializers(self):
        super().add_serializers()
        taggable.TaggableSerializerMixin.add_serializers(self)
        annotatable.AnnotatableSerializerMixin.add_serializers(self)

        serializers: dict[str, base.Serializer] = {
            "hid": lambda item, key, **context: item.hid if item.hid is not None else -1,
            "model_class": lambda item, key, **context: "HistoryDatasetAssociation",
            "history_content_type": lambda item, key, **context: "dataset",
            "hda_ldda": lambda item, key, **context: "hda",
            "type_id": self.serialize_type_id,
            "copied_from_ldda_id": lambda item, key, **context: self.serialize_id(
                item, "copied_from_library_dataset_dataset_association_id", **context
            ),
            "history_id": self.serialize_id,
            # remapped
            "misc_info": self._remap_from("info"),
            "misc_blurb": self._remap_from("blurb"),
            "file_ext": self._remap_from("extension"),
            "file_path": self._remap_from("file_name"),
            "resubmitted": lambda item, key, **context: self.hda_manager.has_been_resubmitted(item),
            "display_apps": self.serialize_display_apps,
            "display_types": self.serialize_old_display_applications,
            # 'url'   : url_for( 'history_content_typed', history_id=encoded_history_id, id=encoded_id, type="dataset" ),
            # TODO: this intermittently causes a routes.GenerationException - temp use the legacy route to prevent this
            #   see also: https://trello.com/c/5d6j4X5y
            #   see also: https://sentry.galaxyproject.org/galaxy/galaxy-main/group/20769/events/9352883/
            "url": lambda item, key, **context: self.url_for(
                "history_content",
                history_id=self.app.security.encode_id(item.history_id),
                id=self.app.security.encode_id(item.id),
                context=context,
            ),
            # TODO: backwards compat: need to go away
            "download_url": lambda item, key, **context: self.url_for(
                "history_contents_download",
                history_id=self.app.security.encode_id(item.history.id),
                history_content_id=self.app.security.encode_id(item.id),
                context=context,
            ),
            "parent_id": self.serialize_id,
            # TODO: to DatasetAssociationSerializer
            "accessible": lambda item, key, user=None, **c: self.manager.is_accessible(item, user, **c),
            "api_type": lambda item, key, **context: "file",
            "type": lambda item, key, **context: "file",
            "created_from_basename": lambda item, key, **context: item.created_from_basename,
            "object_store_id": lambda item, key, **context: item.object_store_id,
            "quota_source_label": lambda item, key, **context: item.dataset.quota_source_label,
            "hashes": lambda item, key, **context: [h.to_dict() for h in item.hashes],
            "sources": lambda item, key, **context: [s.to_dict() for s in item.sources],
            "drs_id": lambda item, key, **context: f"hda-{self.app.security.encode_id(item.id, kind='drs')}",
        }
        self.serializers.update(serializers)

    def serialize(self, item, keys, user=None, **context):
        """
        Override to hide information to users not able to access.
        """
        # TODO: to DatasetAssociationSerializer
        if not self.manager.is_accessible(item, user, **context):
            keys = self._view_to_keys("inaccessible")
        return super().serialize(item, keys, user=user, **context)

    def serialize_display_apps(self, item, key, trans: ProvidesAppContext | None = None, **context):
        """
        Return dictionary containing new-style display app urls.
        """
        hda = item
        display_apps: list[dict[str, Any]] = []
        if hda.state == HistoryDatasetAssociation.states.OK and not hda.deleted:
            for display_app in hda.get_display_applications(trans).values():
                app_links = []
                for link_app in display_app.links.values():
                    app_links.append(
                        {
                            "target": link_app.url.get("target_frame", "_blank"),
                            "href": link_app.get_display_url(hda, trans),
                            "text": gettext.gettext(link_app.name),
                            "app_name": quote_plus(link_app.display_application.id),
                            "link_name": quote_plus(link_app.id),
                        }
                    )
                if app_links:
                    display_apps.append(dict(label=display_app.name, links=app_links))

        return display_apps

    # trans arrives through the serializer dispatch's **context, so it has to be optional here;
    # a request context is required in practice, for trans.request.base.
    def serialize_old_display_applications(self, item, key, trans: "SessionRequestContext | None" = None, **context):
        """
        Return dictionary containing old-style display app urls.
        """
        hda = item
        display_apps: list[dict[str, Any]] = []
        if (
            self.app.config.enable_old_display_applications
            and hda.state == HistoryDatasetAssociation.states.OK
            and not hda.deleted
        ):
            assert trans is not None
            display_link_fn = hda.datatype.get_display_links
            for display_app in hda.datatype.get_display_types():
                target_frame, display_links = display_link_fn(
                    hda,
                    display_app,
                    self.app,
                    trans.request.base,
                )

                if len(display_links) > 0:
                    display_label = hda.datatype.get_display_label(display_app)

                    app_links = []
                    for display_name, display_link in display_links:
                        app_links.append(
                            {"target": target_frame, "href": display_link, "text": gettext.gettext(display_name)}
                        )
                    if app_links:
                        display_apps.append(dict(label=display_label, links=app_links))

        return display_apps


class HDADeserializer(
    datasets.DatasetAssociationDeserializer,
    taggable.TaggableDeserializerMixin,
    annotatable.AnnotatableDeserializerMixin,
):
    """
    Interface/service object for validating and deserializing dictionaries into histories.
    """

    model_manager_class = HDAManager

    def __init__(self, app: MinimalManagerApp):
        super().__init__(app)
        self.hda_manager = self.manager

    def add_deserializers(self):
        super().add_deserializers()
        taggable.TaggableDeserializerMixin.add_deserializers(self)
        annotatable.AnnotatableDeserializerMixin.add_deserializers(self)

        self.deserializers.update(
            {
                "visible": self.deserialize_bool,
                # remapped
                "genome_build": lambda item, key, val, **c: self.deserialize_genome_build(item, "dbkey", val),
                "misc_info": lambda item, key, val, **c: self.deserialize_basestring(
                    item, "info", val, convert_none_to_empty=True
                ),
            }
        )
        self.deserializable_keyset.update(self.deserializers.keys())


class HDAFilterParser(
    datasets.DatasetAssociationFilterParser, taggable.TaggableFilterMixin, annotatable.AnnotatableFilterMixin
):
    model_manager_class = HDAManager
    model_class = HistoryDatasetAssociation

    def _add_parsers(self):
        super()._add_parsers()
        taggable.TaggableFilterMixin._add_parsers(self)
        annotatable.AnnotatableFilterMixin._add_parsers(self)
