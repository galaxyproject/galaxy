import os
from typing import Protocol

from yaml import safe_load

from galaxy.util.config_templates import (
    apply_syntactic_sugar,
    find_template,
    find_template_by,
    InstanceDefinition,
    RawTemplateConfig,
    TemplateReference,
    validate_secrets_and_variables,
    verify_vault_configured_if_uses_secrets,
)
from .models import (
    EventTargetTemplate,
    EventTargetTemplateCatalog,
    EventTargetTemplateSummaries,
)

SECRETS_NEED_VAULT_MESSAGE = (
    "The event target templates configuration can not be used - a Galaxy vault must be configured for templates "
    "that use secrets - please set the vault_config_file configuration option to point at a valid vault "
    "configuration."
)


class AppConfigProtocol(Protocol):
    event_target_templates: list[RawTemplateConfig] | None
    event_target_templates_config_file: str | None


class ConfiguredEventTargetTemplates:
    catalog: EventTargetTemplateCatalog

    def __init__(self, catalog: EventTargetTemplateCatalog):
        self.catalog = catalog

    @staticmethod
    def from_app_config(config: AppConfigProtocol, vault_configured: bool = False) -> "ConfiguredEventTargetTemplates":
        raw_config = config.event_target_templates
        if raw_config is None:
            config_file = config.event_target_templates_config_file
            if config_file and os.path.exists(config_file):
                with open(config_file) as f:
                    raw_config = safe_load(f)
        if raw_config is None:
            raw_config = []
        catalog = raw_config_to_catalog(raw_config)
        verify_vault_configured_if_uses_secrets(catalog, vault_configured, SECRETS_NEED_VAULT_MESSAGE)
        return ConfiguredEventTargetTemplates(catalog)

    @property
    def summaries(self) -> EventTargetTemplateSummaries:
        summaries = []
        for template in self.catalog.root:
            template_dict = template.model_dump()
            configuration = template_dict.pop("configuration")
            template_dict.pop("environment")
            template_dict["type"] = configuration["type"]
            summaries.append(template_dict)
        return EventTargetTemplateSummaries.model_validate(summaries)

    def find_template(self, instance_reference: TemplateReference) -> EventTargetTemplate:
        """Find the corresponding template and throw ObjectNotFound if not available."""
        return find_template(self.catalog.root, instance_reference, "event target")

    def find_template_by(self, template_id: str, template_version: int) -> EventTargetTemplate:
        return find_template_by(self.catalog.root, template_id, template_version, "event target")

    def validate(self, instance: InstanceDefinition) -> None:
        template = self.find_template(instance)
        validate_secrets_and_variables(instance, template)


def raw_config_to_catalog(raw_config: list[RawTemplateConfig]) -> EventTargetTemplateCatalog:
    effective_root = apply_syntactic_sugar(raw_config)
    return EventTargetTemplateCatalog.model_validate(effective_root)
