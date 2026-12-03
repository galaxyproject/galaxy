"""Tests for dispatching post job actions to step outputs with no job."""

import inspect
import logging

from galaxy.job_execution.actions.post import (
    ActionBox,
    DefaultJobAction,
)
from galaxy.model import (
    Dataset,
    HistoryDatasetAssociation,
    Job,
    PostJobAction,
)


def _all_action_classes():
    def descend(action_class):
        yield action_class
        for subclass in action_class.__subclasses__():
            yield from descend(subclass)

    return list(descend(DefaultJobAction))


def _implements_mapped_over(action_class):
    # getattr_static rather than a plain attribute read - it hands back the classmethod
    # object itself, so __func__ reaches the underlying function to compare identity.
    def underlying(cls):
        return inspect.getattr_static(cls, "execute_on_mapped_over").__func__

    return underlying(action_class) is not underlying(DefaultJobAction)


def test_supports_mapped_over_matches_implementation():
    """supports_mapped_over has to agree with what the class actually overrides.

    ActionBox skips and warns about actions that do not set it, so a stale flag
    either drops a working action or lets an unimplemented one through as a
    no-op - which is what the flag exists to make noisy.
    """
    for action_class in _all_action_classes():
        assert action_class.supports_mapped_over == _implements_mapped_over(action_class), action_class.name


def test_mapped_over_output_actions_are_supported():
    """Every action ToolModule applies to mapped over outputs must implement it."""
    for action_type in ActionBox.mapped_over_output_actions:
        assert ActionBox.actions[action_type].supports_mapped_over, action_type


def _dispatch(action_type, step_outputs):
    # No trans or session - a step output with no job is already in the history, so
    # the actions that run here only touch the output they are handed.
    pja = PostJobAction(action_type, output_name="", action_arguments={"newname": "renamed"})
    ActionBox.execute_on_mapped_over(None, None, pja, {}, step_outputs)


def _warnings(caplog):
    return [record for record in caplog.records if record.levelno >= logging.WARNING]


def test_unsupported_action_warns_instead_of_running(caplog):
    """An old workflow may contain an EmailAction on a jobless step."""
    _dispatch("EmailAction", {})
    assert [record for record in _warnings(caplog) if "EmailAction" in record.getMessage()]


def test_supported_action_still_runs(caplog):
    """The rename has to actually reach the output, not just avoid the warning."""
    output = HistoryDatasetAssociation(name="original")
    _dispatch("RenameDatasetAction", {"output": output})
    assert output.name == "renamed"
    assert _warnings(caplog) == []


def test_unknown_action_is_ignored(caplog):
    _dispatch("NoSuchAction", {})
    assert _warnings(caplog) == []


class _Session:
    """Collects what applying actions to a job adds."""

    def __init__(self):
        self.added: list = []

    def add(self, obj):
        self.added.append(obj)


def _apply_rename_and_hide(apply=ActionBox.apply_to_job):
    rename = PostJobAction("RenameDatasetAction", output_name="out1", action_arguments={"newname": "renamed"})
    hide = PostJobAction("HideDatasetAction", output_name="out1", action_arguments={})
    job = Job()
    hda = HistoryDatasetAssociation(name="original")
    hda.dataset = Dataset()
    job.add_output_dataset("out1", hda)
    session = _Session()
    apply(None, session, [rename, hide], job)
    attached = [pjaa.post_job_action.action_type for pjaa in session.added]
    return hda, attached


def test_apply_to_job_runs_immediate_actions_and_attaches_the_others():
    hda, attached = _apply_rename_and_hide()

    assert (hda.name, hda.visible) == ("renamed", True)
    assert attached == ["HideDatasetAction"]


def test_apply_requested_to_job_also_attaches_the_actions_it_runs():
    hda, attached = _apply_rename_and_hide(apply=ActionBox.apply_requested_to_job)

    assert (hda.name, hda.visible) == ("renamed", True)
    assert attached == ["HideDatasetAction", "RenameDatasetAction"]
