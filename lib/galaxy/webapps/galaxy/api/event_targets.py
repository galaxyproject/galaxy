import logging

from fastapi import (
    Body,
    Path,
    Response,
    status,
)
from pydantic import UUID4

from galaxy.event_targets.templates import EventTargetTemplateSummaries
from galaxy.managers._config_templates import (
    CreateInstancePayload,
    ModifyInstancePayload,
    TestModifyInstancePayload,
)
from galaxy.managers.context import ProvidesUserContext
from galaxy.managers.event_target_instances import (
    EventTargetInstancesManager,
    UserEventTargetModel,
)
from galaxy.model import User
from galaxy.util.config_templates import PluginStatus
from . import (
    depends,
    DependsOnTrans,
    DependsOnUser,
    Router,
)

log = logging.getLogger(__name__)

router = Router(tags=["event_targets"])


UserEventTargetIdPathParam: UUID4 = Path(
    ..., title="User Event Target UUID", description="The UUID of a persisted UserEventTarget object."
)


@router.cbv
class FastAPIEventTargets:
    event_target_instances_manager: EventTargetInstancesManager = depends(EventTargetInstancesManager)
    user: User = DependsOnUser

    @router.get(
        "/api/event_target_templates",
        summary="Get a list of event target templates available to build user defined event targets from",
        response_description="A list of the configured event target templates.",
        operation_id="event_targets__templates_index",
    )
    def index_templates(
        self,
        trans: ProvidesUserContext = DependsOnTrans,
    ) -> EventTargetTemplateSummaries:
        return self.event_target_instances_manager.summaries

    @router.post(
        "/api/event_target_instances",
        summary="Create a user-bound event target.",
        operation_id="event_targets__create_instance",
    )
    def create(
        self,
        trans: ProvidesUserContext = DependsOnTrans,
        payload: CreateInstancePayload = Body(...),
    ) -> UserEventTargetModel:
        return self.event_target_instances_manager.create_instance(trans, payload)

    @router.post(
        "/api/event_target_instances/test",
        summary="Test payload for creating a user-bound event target.",
        operation_id="event_targets__test_new_instance_configuration",
    )
    def test_instance_configuration(
        self,
        trans: ProvidesUserContext = DependsOnTrans,
        payload: CreateInstancePayload = Body(...),
    ) -> PluginStatus:
        return self.event_target_instances_manager.plugin_status(trans, payload)

    @router.get(
        "/api/event_target_instances",
        summary="Get a list of persisted event targets defined by the requesting user.",
        operation_id="event_targets__instances_index",
    )
    def instance_index(
        self,
        trans: ProvidesUserContext = DependsOnTrans,
    ) -> list[UserEventTargetModel]:
        return self.event_target_instances_manager.index(trans)

    @router.get(
        "/api/event_target_instances/{uuid}",
        summary="Get a persisted user event target.",
        operation_id="event_targets__instances_get",
    )
    def instances_show(
        self,
        trans: ProvidesUserContext = DependsOnTrans,
        uuid: UUID4 = UserEventTargetIdPathParam,
    ) -> UserEventTargetModel:
        return self.event_target_instances_manager.show(trans, uuid)

    @router.get(
        "/api/event_target_instances/{uuid}/test",
        summary="Test an event target and return status.",
        operation_id="event_targets__instances_test_instance",
    )
    def instance_test(
        self,
        trans: ProvidesUserContext = DependsOnTrans,
        uuid: UUID4 = UserEventTargetIdPathParam,
    ) -> PluginStatus:
        return self.event_target_instances_manager.plugin_status_for_instance(trans, uuid)

    @router.put(
        "/api/event_target_instances/{uuid}",
        summary="Update or upgrade a user event target.",
        operation_id="event_targets__instances_update",
    )
    def update_instance(
        self,
        trans: ProvidesUserContext = DependsOnTrans,
        uuid: UUID4 = UserEventTargetIdPathParam,
        payload: ModifyInstancePayload = Body(...),
    ) -> UserEventTargetModel:
        return self.event_target_instances_manager.modify_instance(trans, uuid, payload)

    @router.post(
        "/api/event_target_instances/{uuid}/test",
        summary="Test updating or upgrading a user event target.",
        operation_id="event_targets__test_instances_update",
    )
    def test_update_instance(
        self,
        trans: ProvidesUserContext = DependsOnTrans,
        uuid: UUID4 = UserEventTargetIdPathParam,
        payload: TestModifyInstancePayload = Body(...),
    ) -> PluginStatus:
        return self.event_target_instances_manager.test_modify_instance(trans, uuid, payload)

    @router.delete(
        "/api/event_target_instances/{uuid}",
        summary="Purge a user event target.",
        operation_id="event_targets__instances_purge",
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def purge_instance(
        self,
        trans: ProvidesUserContext = DependsOnTrans,
        uuid: UUID4 = UserEventTargetIdPathParam,
    ) -> Response:
        self.event_target_instances_manager.purge_instance(trans, uuid)
        return Response(status_code=status.HTTP_204_NO_CONTENT)
