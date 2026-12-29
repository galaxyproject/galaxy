"""Tool patch collections applied at tool load, end to end."""

import os
from typing import Any

from galaxy.tool_util.parser import get_tool_source
from galaxy.tools.evaluation import global_tool_errors
from galaxy.util import galaxy_directory
from galaxy_test.base.populators import DatasetPopulator
from galaxy_test.driver import integration_util

FIXTURES = os.path.join(galaxy_directory(), "test", "functional", "tool_patches")
FUNCTIONAL_TOOLS = os.path.join(galaxy_directory(), "test", "functional", "tools")
TOOL_ID = "identifier_single_unsanitized"
COPY_TOOL_ID = "copy_input_lines"


def _inputs(hda_id: str) -> dict[str, Any]:
    return {"input1": {"src": "hda", "id": hda_id}}


class BaseToolPatchesIntegrationTestCase(integration_util.IntegrationTestCase):
    framework_tool_and_types = True
    collection: str = "identifier_single_unsanitized"
    tool_id: str = TOOL_ID
    dataset_populator: DatasetPopulator

    def setUp(self) -> None:
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)

    @classmethod
    def handle_galaxy_config_kwds(cls, config) -> None:
        super().handle_galaxy_config_kwds(config)
        config["tool_patch_paths"] = [os.path.join(FIXTURES, cls.collection)]

    def _patch_states(self) -> list[dict]:
        response = self._get(f"tools/{self.tool_id}", admin=True)
        self._assert_status_code_is(response, 200)
        return response.json()["patches"]

    def _listed_tool(self, admin: bool = False, anon: bool = False, **params) -> dict:
        response = self._get("tools", data=params, admin=admin, anon=anon)
        self._assert_status_code_is(response, 200)
        items = response.json()
        # In panel structure the tools sit in each section's elems.
        tools = [elem for item in items for elem in item.get("elems", [item])]
        (tool,) = [tool for tool in tools if tool.get("id") == self.tool_id]
        return tool

    def _raw_tool_source(self) -> str:
        response = self._get(f"tools/{self.tool_id}/raw_tool_source", admin=True)
        self._assert_status_code_is(response, 200)
        return response.text

    def _run_tool(self, history_id: str, hda_id: str) -> dict:
        run = self.dataset_populator.run_tool(self.tool_id, _inputs(hda_id), history_id)
        self.dataset_populator.wait_for_job(run["jobs"][0]["id"], assert_ok=True)
        return run


class TestToolPatchApplied(BaseToolPatchesIntegrationTestCase):
    def test_api_reports_patch(self):
        (state,) = self._patch_states()
        assert state["state"] == "applied"
        assert state["key"] == "_local/identifier_single_unsanitized/1.0.0"
        assert state["reproducibility"] == "unusual_inputs"
        assert "contained a dot" in state["reproducibility_doc"]
        assert "#set $clean_identifier" in self._raw_tool_source()

    def test_patch_states_are_shown_to_admins_only(self):
        for anon in (False, True):
            response = self._get(f"tools/{TOOL_ID}", anon=anon)
            self._assert_status_code_is(response, 200)
            assert "patches" not in response.json()
        for in_panel in (False, True):
            # The toolbox caches admin and non-admin payloads apart; ask both ways in turn.
            for admin, anon in ((False, False), (True, False), (False, True), (True, False)):
                tool = self._listed_tool(admin=admin, anon=anon, in_panel=in_panel)
                assert ("patches" in tool) is admin

    def test_job_runs_patched_command(self):
        with self.dataset_populator.test_history() as history_id:
            hda = self.dataset_populator.new_dataset(history_id, content="1\n", name="a.b", wait=True)
            run = self._run_tool(history_id, hda["id"])
            content = self.dataset_populator.get_history_dataset_content(history_id, dataset=run["outputs"][0])
            assert content.splitlines()[0] == "identifier a_b"


class TestToolPatchAppliedCachedToolbox(TestToolPatchApplied):
    """The populator stores the patched source and the index carries its state."""

    @classmethod
    def handle_galaxy_config_kwds(cls, config) -> None:
        super().handle_galaxy_config_kwds(config)
        config["use_cached_toolbox"] = True


class TestToolPatchRejectsInputs(BaseToolPatchesIntegrationTestCase):
    collection = "identifier_single_unsanitized_validator"

    def test_rejects_inputs_patch_applies(self):
        (state,) = self._patch_states()
        assert (state["state"], state["reproducibility"]) == ("applied", "rejects_inputs")


class TestToolPatchAppliedWithAdvisory(BaseToolPatchesIntegrationTestCase):
    """A file with ops and an advisory: the ops apply and the advisory stays open."""

    collection = "identifier_single_unsanitized_advisory"

    def test_api_reports_the_advisory_of_an_applied_patch(self):
        (state,) = self._patch_states()
        assert state["state"] == "applied"
        advisory = state["advisory"]
        assert (advisory["code"], advisory["level"], advisory["vulnerable"]) == ("partial_fix", "must_fix", True)
        assert advisory["message"] == "The patch covers part of the advisory. Upgrade to 1.0.1 or later."
        assert self._listed_tool(admin=True)["patches"] == [state]
        assert "#set $clean_identifier" in self._raw_tool_source()


class TestToolPatchScriptGuard(BaseToolPatchesIntegrationTestCase):
    """script_sha256 names a file in the tool directory whose content matches, so the ops apply."""

    collection = "identifier_single_unsanitized_script_guard"

    def test_matching_script_guard_applies(self):
        (state,) = self._patch_states()
        assert (state["state"], state["detail"]) == ("applied", None)
        assert "#set $clean_identifier" in self._raw_tool_source()


class TestToolPatchScriptGuardCachedToolbox(TestToolPatchScriptGuard):
    """The populator checks the guard against the tool directory of the file it stores."""

    @classmethod
    def handle_galaxy_config_kwds(cls, config) -> None:
        super().handle_galaxy_config_kwds(config)
        config["use_cached_toolbox"] = True


class TestToolPatchScriptGuardMismatch(BaseToolPatchesIntegrationTestCase):
    """script_sha256 names a file whose content differs: the tool loads unpatched, with the file's advisory."""

    collection = "identifier_single_unsanitized_script_guard_mismatch"

    def test_differing_script_guard_is_a_mismatch(self):
        mismatch, advisory = self._patch_states()
        assert (mismatch["state"], mismatch["advisory"]["code"]) == ("mismatch", "revision_mismatch")
        assert mismatch["detail"].startswith(
            "the installed script identifier_single_unsanitized.xml differs from the one in script_sha256"
        )
        assert (advisory["state"], advisory["advisory"]["code"]) == ("advisory", "partial_fix")
        unpatched = get_tool_source(os.path.join(FUNCTIONAL_TOOLS, f"{TOOL_ID}.xml"))
        assert self._raw_tool_source() == unpatched.to_string()


class TestToolPatchAlreadyApplied(BaseToolPatchesIntegrationTestCase):
    """The same id and version, already holding the patched text."""

    @classmethod
    def handle_galaxy_config_kwds(cls, config) -> None:
        super().handle_galaxy_config_kwds(config)
        conf_dir = cls.temp_config_dir("tool_patches_fixed")
        os.makedirs(conf_dir, exist_ok=True)
        conf_path = os.path.join(conf_dir, "tool_patches_fixed_conf.xml")
        with open(conf_path, "w") as f:
            f.write(
                f'<toolbox tool_path="{FUNCTIONAL_TOOLS}"><tool file="identifier_single_unsanitized_fixed.xml" /></toolbox>'
            )
        config["tool_config_file"] = conf_path

    def test_already_applied_leaves_source_unchanged(self):
        (state,) = self._patch_states()
        assert state["state"] == "already_applied"
        unpatched = get_tool_source(os.path.join(FUNCTIONAL_TOOLS, "identifier_single_unsanitized_fixed.xml"))
        assert self._raw_tool_source() == unpatched.to_string()


class TestToolPatchFirstCollectionSupplies(BaseToolPatchesIntegrationTestCase):
    """Two collections hold the tool: the first supplies its patch and the second is ignored for it."""

    @classmethod
    def handle_galaxy_config_kwds(cls, config) -> None:
        super().handle_galaxy_config_kwds(config)
        config["tool_patch_paths"] = [
            os.path.join(FIXTURES, name)
            for name in ("identifier_single_unsanitized_validator", "identifier_single_unsanitized", "copy_input_lines")
        ]

    def test_first_collection_supplies_the_patch(self):
        (state,) = self._patch_states()
        assert (state["state"], state["reproducibility"]) == ("applied", "rejects_inputs")
        assert state["collection"]["name"] == "identifier-single-unsanitized-validator-test"
        assert state["shadowed"] == [{"name": "identifier-single-unsanitized-test", "version": "2026.11.25"}]
        assert self._listed_tool(admin=True)["patches"] == [state]
        raw = self._raw_tool_source()
        assert 'type="empty_dataset"' in raw and "#set $clean_identifier" not in raw

    def test_collection_holding_another_tool_still_applies(self):
        response = self._get(f"tools/{COPY_TOOL_ID}", admin=True)
        self._assert_status_code_is(response, 200)
        (state,) = response.json()["patches"]
        assert (state["state"], state["collection"]["name"], state["shadowed"]) == (
            "applied",
            "copy-input-lines-test",
            [],
        )


class TestToolPatchFirstCollectionSuppliesCachedToolbox(TestToolPatchFirstCollectionSupplies):
    """The populator stores the first collection's patch and the index carries the shadowed collections."""

    @classmethod
    def handle_galaxy_config_kwds(cls, config) -> None:
        super().handle_galaxy_config_kwds(config)
        config["use_cached_toolbox"] = True


SITE_COLLECTION = {"name": "identifier-single-unsanitized-site-test", "version": "2026.12.07"}
CHECKS_COLLECTION = {"name": "identifier-single-unsanitized-checks-test", "version": "2026.12.07"}
PATCH_PATH = f"patches/_local/{TOOL_ID}/1.0.0.yml"
CHECK_REASON = "The input's element identifier reaches the command unchanged."


class TestToolPatchExposed(BaseToolPatchesIntegrationTestCase):
    """A collection listed first has a file for the tool without its fix. The later collection's check finds the
    loaded tool unfixed: the tool is exposed, and still loads and runs unpatched."""

    @classmethod
    def handle_galaxy_config_kwds(cls, config) -> None:
        super().handle_galaxy_config_kwds(config)
        config["tool_patch_paths"] = [
            os.path.join(FIXTURES, name)
            for name in ("identifier_single_unsanitized_site_advisory", "identifier_single_unsanitized_checks")
        ]

    def test_api_reports_the_exposed_state(self):
        advisory, exposed = self._patch_states()
        assert (advisory["state"], advisory["collection"], advisory["checks"]) == ("advisory", SITE_COLLECTION, None)
        assert advisory["shadowed"] == [CHECKS_COLLECTION]
        assert {
            key: exposed[key]
            for key in ("state", "kind", "key", "collection", "path", "detail", "shadowed", "checks", "failed_checks")
        } == {
            "state": "exposed",
            "kind": "security",
            "key": f"_local/{TOOL_ID}/1.0.0",
            "collection": CHECKS_COLLECTION,
            "path": PATCH_PATH,
            "detail": f"shadowed by {SITE_COLLECTION['name']} {SITE_COLLECTION['version']}",
            "shadowed": [],
            "checks": "failed",
            "failed_checks": [CHECK_REASON],
        }
        assert self._listed_tool(admin=True)["patches"] == [advisory, exposed]

    def test_exposed_tool_loads_and_runs_unpatched(self):
        unpatched = get_tool_source(os.path.join(FUNCTIONAL_TOOLS, f"{TOOL_ID}.xml"))
        assert self._raw_tool_source() == unpatched.to_string()
        with self.dataset_populator.test_history() as history_id:
            hda = self.dataset_populator.new_dataset(history_id, content="1\n", name="a.b", wait=True)
            run = self._run_tool(history_id, hda["id"])
            content = self.dataset_populator.get_history_dataset_content(history_id, dataset=run["outputs"][0])
            assert content.splitlines()[0] == "identifier a.b"


class TestToolPatchChecksPass(BaseToolPatchesIntegrationTestCase):
    """The collection with the fix and its check listed first: the patch applies and the check passes on the
    patched tool, so nothing is exposed."""

    @classmethod
    def handle_galaxy_config_kwds(cls, config) -> None:
        super().handle_galaxy_config_kwds(config)
        config["tool_patch_paths"] = [
            os.path.join(FIXTURES, name)
            for name in ("identifier_single_unsanitized_checks", "identifier_single_unsanitized_site_advisory")
        ]

    def test_api_reports_the_passing_checks(self):
        (state,) = self._patch_states()
        assert (state["state"], state["collection"], state["path"]) == ("applied", CHECKS_COLLECTION, PATCH_PATH)
        assert (state["checks"], state["failed_checks"], state["shadowed"]) == ("passed", [], [SITE_COLLECTION])
        assert "#set $clean_identifier" in self._raw_tool_source()


class TestToolPatchExposedCachedToolbox(TestToolPatchExposed):
    """The populator records the exposed state and the cached toolbox serves the stored, unpatched tool."""

    @classmethod
    def handle_galaxy_config_kwds(cls, config) -> None:
        super().handle_galaxy_config_kwds(config)
        config["use_cached_toolbox"] = True


class TestToolPatchUnreadable(BaseToolPatchesIntegrationTestCase):
    """A security patch file with something only a later Galaxy knows: the tool isn't loaded, so it can't be used."""

    collection = "identifier_single_unsanitized_later_format"

    @classmethod
    def handle_galaxy_config_kwds(cls, config) -> None:
        super().handle_galaxy_config_kwds(config)
        # Shared by every server this process starts, so drop what an earlier one reported.
        global_tool_errors.error_stack.clear()

    def test_tool_is_not_loaded(self):
        response = self._get("tools", data={"in_panel": False}, admin=True)
        self._assert_status_code_is(response, 200)
        listed = {tool["id"] for tool in response.json()}
        # tools without a patch file load as usual
        assert TOOL_ID not in listed and COPY_TOOL_ID in listed
        with self.dataset_populator.test_history() as history_id:
            hda = self.dataset_populator.new_dataset(history_id, content="1\n", name="a.b", wait=True)
            response = self.dataset_populator.run_tool_raw(TOOL_ID, _inputs(hda["id"]), history_id)
            self._assert_status_code_is(response, 400)
            assert response.json()["err_msg"] == "Tool not found."

    def test_admins_are_told_why(self):
        response = self._get("tools/error_stack", admin=True)
        self._assert_status_code_is(response, 200)
        (error,) = [e["error"] for e in response.json() if TOOL_ID in e["error"]]
        assert "is not loaded: Galaxy can't read patches/_local/identifier_single_unsanitized/1.0.0.yml" in error


class TestToolPatchUnreadableCachedToolbox(TestToolPatchUnreadable):
    """The populator leaves the refused tool out of the index and reports why."""

    @classmethod
    def handle_galaxy_config_kwds(cls, config) -> None:
        super().handle_galaxy_config_kwds(config)
        config["use_cached_toolbox"] = True
