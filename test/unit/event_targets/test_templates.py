"""Unit tests for the event target template catalog."""

import glob
import os

import pytest
import yaml

from galaxy.event_targets.templates import (
    GitHubDispatchEventTargetConfiguration,
    HttpEventTargetConfiguration,
    template_to_configuration,
)
from galaxy.event_targets.templates.manager import raw_config_to_catalog
from galaxy.util.config_templates import validate_secrets_and_variables

EXAMPLES = os.path.join(
    os.path.dirname(__file__), "..", "..", "..", "lib", "galaxy", "event_targets", "templates", "examples"
)


def _catalog():
    raw = []
    for path in sorted(glob.glob(os.path.join(EXAMPLES, "*.yml"))):
        with open(path) as f:
            raw.extend(yaml.safe_load(f))
    return {template.id: template for template in raw_config_to_catalog(raw).root}


def test_examples_load():
    assert set(_catalog()) == {"github_dispatch", "webhook", "webhook_bearer_token"}


def test_github_dispatch_example_defaults_event_type():
    configuration = template_to_configuration(
        _catalog()["github_dispatch"], {"repository": "galaxyproject/idc"}, {"token": "github_pat_x"}, {}, {}
    )
    assert configuration == GitHubDispatchEventTargetConfiguration(
        type="github_dispatch",
        repository="galaxyproject/idc",
        token="github_pat_x",
        event_type="galaxy-workflow-invocation",
    )


def test_bearer_token_example_builds_authorization_header():
    configuration = template_to_configuration(
        _catalog()["webhook_bearer_token"], {"url": "https://example.org/hook"}, {"token": "t"}, {}, {}
    )
    assert isinstance(configuration, HttpEventTargetConfiguration)
    assert configuration.headers == {"Authorization": "Bearer t"}


class _Instance:
    def __init__(self, template, variables, secrets):
        self.template_id = template.id
        self.template_version = template.version
        self.variables = variables
        self.secrets = secrets


def test_instance_must_define_required_secrets():
    template = _catalog()["webhook"]
    with pytest.raises(Exception, match="signing_secret"):
        validate_secrets_and_variables(_Instance(template, {"url": "https://example.org/hook"}, {}), template)
