"""Manage the event targets users create from the event target template catalog."""

import logging
from typing import (
    cast,
    get_args,
    Literal,
)
from uuid import (
    UUID,
    uuid4,
)

from pydantic import (
    BaseModel,
    UUID4,
)

from galaxy.config import GalaxyAppConfiguration
from galaxy.event_targets.delivery import validate_target
from galaxy.event_targets.templates import (
    ConfiguredEventTargetTemplates,
    EventTargetConfiguration,
    EventTargetTemplate,
    EventTargetTemplateSummaries,
    EventTargetTemplateType,
    template_to_configuration,
)
from galaxy.exceptions import (
    ItemOwnershipException,
    ObjectNotFound,
    RequestParameterInvalidException,
)
from galaxy.managers.context import ProvidesUserContext
from galaxy.model import (
    User,
    UserEventTarget,
)
from galaxy.model.scoped_session import galaxy_scoped_session
from galaxy.security.vault import Vault
from galaxy.util.config_parsers import IpAllowedListEntryT
from galaxy.util.config_templates import (
    PluginAspectStatus,
    PluginStatus,
    settings_exception_to_status,
    status_template_definition,
    TemplateVariableValueType,
    validate_no_extra_secrets_defined,
    validate_no_extra_variables_defined,
)
from ._config_templates import (
    CanTestPluginStatus,
    CreateInstancePayload,
    CreateTestTarget,
    ModifyInstancePayload,
    prepare_environment,
    prepare_template_parameters_for_testing,
    purge_template_instance,
    recover_secrets,
    save_template_instance,
    sort_templates,
    TemplateServerConfiguration,
    TestModifyInstancePayload,
    TestUpdateInstancePayload,
    TestUpgradeInstancePayload,
    to_template_reference,
    update_instance_secret,
    update_template_instance,
    updated_template_variables,
    UpdateInstancePayload,
    UpdateInstanceSecretPayload,
    UpdateTestTarget,
    upgrade_secrets,
    UpgradeInstancePayload,
    UpgradeTestTarget,
)

log = logging.getLogger(__name__)


class UserEventTargetModel(BaseModel):
    uuid: UUID4
    name: str
    description: str | None
    hidden: bool
    active: bool
    purged: bool
    type: EventTargetTemplateType
    template_id: str
    template_version: int
    variables: dict[str, TemplateVariableValueType] | None
    secrets: list[str]


UseSavedConfiguration = Literal["fallback", "preferred", "never"]


class EventTargetsConfig:
    """The Galaxy configuration event targets depend on."""

    user_config_templates_use_saved_configuration: UseSavedConfiguration
    fetch_url_allowlist_ips: list[IpAllowedListEntryT]

    def __init__(
        self,
        user_config_templates_use_saved_configuration: UseSavedConfiguration = "fallback",
        fetch_url_allowlist_ips: list[IpAllowedListEntryT] | None = None,
    ):
        self.user_config_templates_use_saved_configuration = user_config_templates_use_saved_configuration
        self.fetch_url_allowlist_ips = fetch_url_allowlist_ips or []

    @staticmethod
    def from_app_config(config: GalaxyAppConfiguration) -> "EventTargetsConfig":
        use_saved_configuration = config.user_config_templates_use_saved_configuration
        assert use_saved_configuration in get_args(UseSavedConfiguration)
        return EventTargetsConfig(
            user_config_templates_use_saved_configuration=cast(UseSavedConfiguration, use_saved_configuration),
            fetch_url_allowlist_ips=config.fetch_url_allowlist_ips,
        )


class EventTargetInstancesManager:
    def __init__(
        self,
        catalog: ConfiguredEventTargetTemplates,
        sa_session: galaxy_scoped_session,
        vault: Vault,
        app_config: EventTargetsConfig,
    ):
        self._catalog = catalog
        self._sa_session = sa_session
        self._app_vault = vault
        self._app_config = app_config

    @property
    def summaries(self) -> EventTargetTemplateSummaries:
        return self._catalog.summaries

    @property
    def ip_allowlist(self) -> list[IpAllowedListEntryT]:
        return self._app_config.fetch_url_allowlist_ips

    def index(self, trans: ProvidesUserContext) -> list[UserEventTargetModel]:
        targets = self._sa_session.query(UserEventTarget).filter(UserEventTarget.user_id == trans.user.id).all()
        return [self._to_model(target) for target in targets]

    def show(self, trans: ProvidesUserContext, uuid: UUID4) -> UserEventTargetModel:
        return self._to_model(self._get(trans, uuid))

    def purge_instance(self, trans: ProvidesUserContext, uuid: UUID4) -> None:
        purge_template_instance(trans, self._get(trans, uuid), self._app_config)

    def modify_instance(
        self, trans: ProvidesUserContext, uuid: UUID4, payload: ModifyInstancePayload
    ) -> UserEventTargetModel:
        target = self._get(trans, uuid)
        if isinstance(payload, UpgradeInstancePayload):
            template = self._get_and_validate_target_upgrade_template(target, payload)
            target.template_version = template.version
            target.template_definition = template.model_dump()
            target.template_variables = updated_template_variables(payload.variables, target, template)
            upgrade_secrets(trans, target, template, payload, self._app_config)
            save_template_instance(self._sa_session, target)
        elif isinstance(payload, UpdateInstanceSecretPayload):
            update_instance_secret(trans, target, self._get_template(target), payload, self._app_config)
        else:
            assert isinstance(payload, UpdateInstancePayload)
            update_template_instance(self._sa_session, target, payload, self._get_template(target))
        return self._to_model(target)

    def create_instance(self, trans: ProvidesUserContext, payload: CreateInstancePayload) -> UserEventTargetModel:
        self._catalog.validate(payload)
        template = self._catalog.find_template(payload)
        target = UserEventTarget()
        target.user_id = trans.user.id
        target.uuid = uuid4().hex
        target.template_definition = template.model_dump()
        target.template_id = template.id
        target.template_version = template.version
        target.template_variables = payload.variables
        target.name = payload.name
        target.description = payload.description
        save_template_instance(self._sa_session, target)
        # As for user file sources: the target needs its uuid before its secrets can be written to the vault.
        user_vault = trans.user_vault
        recorded_secrets = []
        try:
            for secret, value in payload.secrets.items():
                user_vault.write_secret(target.vault_key(secret, self._app_config), value)
                recorded_secrets.append(secret)
        except Exception:
            self._sa_session.delete(target)
            self._sa_session.commit()
            raise
        target.template_secrets = recorded_secrets
        save_template_instance(self._sa_session, target)
        return self._to_model(target)

    def plugin_status(self, trans: ProvidesUserContext, payload: CreateInstancePayload) -> PluginStatus:
        target = CreateTestTarget(payload, UserEventTarget)
        return self._plugin_status(trans, target, self._catalog.find_template(payload))

    def plugin_status_for_instance(self, trans: ProvidesUserContext, uuid: UUID4) -> PluginStatus:
        target = self._get(trans, uuid)
        return self._plugin_status(trans, target, self._catalog.find_template(to_template_reference(target)))

    def test_modify_instance(
        self, trans: ProvidesUserContext, uuid: UUID4, payload: TestModifyInstancePayload
    ) -> PluginStatus:
        target = self._get(trans, uuid)
        if isinstance(payload, TestUpgradeInstancePayload):
            template = self._get_and_validate_target_upgrade_template(target, payload)
            return self._plugin_status(trans, UpgradeTestTarget(target, payload), template)
        assert isinstance(payload, TestUpdateInstancePayload)
        return self._plugin_status(trans, UpdateTestTarget(target, payload), self._get_template(target))

    def get_usable_target(self, user: User, uuid: str) -> UserEventTarget:
        """The user's active event target ``uuid``.

        Raises:
            RequestParameterInvalidException: If the user has no such target, or it is not active.
        """
        try:
            UUID(uuid)
        except ValueError:
            raise RequestParameterInvalidException(f"Event targets are named by their UUID, not {uuid!r}")
        target = self._sa_session.query(UserEventTarget).filter(UserEventTarget.uuid == uuid).one_or_none()
        if target is None or target.user_id != user.id:
            raise RequestParameterInvalidException(f"You have no event target {uuid}")
        if not target.active or target.purged:
            raise RequestParameterInvalidException(f"Your event target '{target.name}' is not active")
        return target

    def configuration_for(self, target: UserEventTarget) -> EventTargetConfiguration:
        """The target's configuration, expanded with its variables and the secrets in its owner's vault."""
        secrets = recover_secrets(target, self._app_vault, self._app_config)
        environment = prepare_environment(target, self._app_vault, self._app_config)
        templates = sort_templates(self._app_config, self._catalog.catalog.root, target)
        return target.event_target_configuration(secrets=secrets, environment=environment, templates=templates)

    def _plugin_status(
        self, trans: ProvidesUserContext, target: CanTestPluginStatus, template: EventTargetTemplate
    ) -> PluginStatus:
        """Check that the template and the target's values make a configuration events can be sent with.

        No event is sent, so a token GitHub would reject, for example, is only found out about with the first event.
        """
        template_definition = status_template_definition(template)
        if template_definition.is_not_ok:
            return PluginStatus(template_definition=template_definition)
        template_settings = self._template_settings_status(trans, target, template)
        return PluginStatus(template_definition=template_definition, template_settings=template_settings)

    def _template_settings_status(
        self, trans: ProvidesUserContext, target: CanTestPluginStatus, template: EventTargetTemplate
    ) -> PluginAspectStatus:
        exception = None
        try:
            parameters = prepare_template_parameters_for_testing(
                trans, template, TemplateServerConfiguration(), target, self._app_vault, self._app_config
            )
            configuration = template_to_configuration(
                template,
                variables=dict(parameters["variables"]),
                secrets=parameters["secrets"],
                user_details=parameters["user_details"],
                environment=parameters["environment"],
            )
            validate_target(configuration, self.ip_allowlist)
        except Exception as e:
            exception = e
        return settings_exception_to_status(exception)

    def _get_and_validate_target_upgrade_template(
        self, target: UserEventTarget, payload: UpgradeInstancePayload | TestUpgradeInstancePayload
    ) -> EventTargetTemplate:
        template = self._get_template(target, payload.template_version)
        validate_no_extra_variables_defined(payload.variables, template)
        validate_no_extra_secrets_defined(payload.secrets, template)
        return template

    def _get(self, trans: ProvidesUserContext, uuid: UUID4) -> UserEventTarget:
        target = self._sa_session.query(UserEventTarget).filter(UserEventTarget.uuid == uuid).one_or_none()
        if target is None:
            raise ObjectNotFound(f"No event target {uuid}")
        if target.user != trans.user:
            raise ItemOwnershipException()
        return target

    def _get_template(self, target: UserEventTarget, template_version: int | None = None) -> EventTargetTemplate:
        return self._catalog.find_template_by(target.template_id, template_version or target.template_version)

    def _to_model(self, target: UserEventTarget) -> UserEventTargetModel:
        return UserEventTargetModel(
            uuid=str(target.uuid),
            name=target.name,
            description=target.description,
            hidden=target.hidden,
            active=target.active,
            purged=target.purged,
            type=target.template.configuration.type,
            template_id=target.template_id,
            template_version=target.template_version,
            variables=target.template_variables,
            secrets=target.template_secrets or [],
        )
