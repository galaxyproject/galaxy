import { createTestingPinia } from "@pinia/testing";
import {
    emittedArg,
    getLocalVue,
    mockUnprivilegedToolsRequest,
    suppressExpectedErrorMessages,
} from "@tests/vitest/helpers";
import { shallowMount, type VueWrapper } from "@vue/test-utils";
import { BFormTextarea } from "bootstrap-vue";
import flushPromises from "flush-promises";
import { setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { defineComponent, nextTick } from "vue";

import { useServerMock } from "@/api/client/__mocks__";
import type GButton from "@/components/BaseComponents/GButton.vue";
import type GModal from "@/components/BaseComponents/GModal.vue";
import { testDatatypesMapper } from "@/components/Datatypes/test_fixtures";
import { Services } from "@/components/Workflow/services";
import { getWorkflowFull } from "@/components/Workflow/workflows.services";
import { resetMockConfig, setMockConfig } from "@/composables/__mocks__/config";
import { getAppRoot } from "@/onload/loadConfig";
import { useDatatypesMapperStore } from "@/stores/datatypesMapperStore";
import { useUndoRedoStore } from "@/stores/undoRedoStore";
import { useWorkflowStateStore } from "@/stores/workflowEditorStateStore";
import { useWorkflowStepStore } from "@/stores/workflowStepStore";

import { getModule, getVersions, saveWorkflow } from "./modules/services";
import { getFilledDefaults, getStateUpgradeMessages } from "./modules/utilities";

import Index from "./Index.vue";
import RefactorConfirmationModal from "./RefactorConfirmationModal.vue";
import SaveChangesModal from "./SaveChangesModal.vue";
import StateUpgradeModal from "./StateUpgradeModal.vue";
import ActivityBar from "@/components/ActivityBar/ActivityBar.vue";
import GFormInput from "@/components/BaseComponents/Form/GFormInput.vue";
import GAlert from "@/components/BaseComponents/GAlert.vue";
import GButtonComponent from "@/components/BaseComponents/GButton.vue";
import ChangesIndicator from "@/components/Common/ChangesIndicator.vue";
import MarkdownEditor from "@/components/Markdown/MarkdownEditor.vue";
import NodeInspector from "@/components/Workflow/Editor/NodeInspector.vue";
import ReadmeEditor from "@/components/Workflow/Editor/ReadmeEditor.vue";
import WorkflowAttributes from "@/components/Workflow/Editor/WorkflowAttributes.vue";
import WorkflowGraph from "@/components/Workflow/Editor/WorkflowGraph.vue";

const GET_APP_ROOT_PREFIX = "prefix/" as const;
// Selectors
// `<script setup>` SFCs compile to nameless component objects (their inferred
// name lives on `__name`, which vue-test-utils 1.x doesn't read). Since
// `Index.vue` is itself `<script setup>`, it resolves these children as direct
// object references rather than string tags, so vue-test-utils' `stubs` option
// (which matches by `.name`) can never target them unless we set `.name`
// ourselves on the shared imported component object before mounting.
(ActivityBar as unknown as { name?: string }).name = "ActivityBar";
(WorkflowGraph as unknown as { name?: string }).name = "WorkflowGraph";
(ChangesIndicator as unknown as { name?: string }).name = "ChangesIndicator";
(MarkdownEditor as unknown as { name?: string }).name = "MarkdownEditor";

const localVue = getLocalVue();

const mockFlashSavedIndicator = vi.fn();

/**
 * Stub for `ActivityBar`, a component `Index.vue` calls methods on directly
 * (`activityBar.value?.isActiveSideBar/setActiveSideBar`). Renders its
 * `side-panel` slot, passing `isActiveSideBar` as the `is-active-side-bar`
 * scoped slot prop, so `WorkflowAttributes` etc. render underneath it, and
 * tracks the "active" panel reactively so `showAttributes()` can switch it.
 */
const activityBarStub = defineComponent({
    data(): { activeSideBar: string } {
        return { activeSideBar: "workflow-editor-attributes" };
    },
    methods: {
        isActiveSideBar(this: { activeSideBar: string }, name: string) {
            return this.activeSideBar === name;
        },
        setActiveSideBar(this: { activeSideBar: string }, name: string) {
            this.activeSideBar = name;
        },
    },
    template: `<div><slot name="side-panel" :is-active-side-bar="isActiveSideBar" /></div>`,
});

function editorStubs() {
    return {
        ActivityBar: activityBarStub,
        // The real textarea, so the save-as tests go through bootstrap-vue's value/update v-model.
        // An auto-stub wouldn't carry its legacy compatConfig and would take modelValue instead.
        BFormTextarea: false,
        WorkflowGraph: {
            template: "<div />",
            props: ["datatypesMapper"],
            methods: {
                fitWorkflow() {},
                setTransform() {},
            },
        },
        // `Index.vue` calls `changesIndicator.value?.flashSavedIndicator()` directly after a
        // successful save; the default auto-stub doesn't expose it, so `onSave` would throw.
        ChangesIndicator: {
            template: "<div />",
            methods: {
                flashSavedIndicator: mockFlashSavedIndicator,
            },
        },
    };
}

// vue-router mocks
const mockPush = vi.fn();
const mockReplace = vi.fn();
let mockRoute: { query: Record<string, string>; fullPath: string } = { query: {}, fullPath: "/" };
vi.mock("vue-router", async (importOriginal) => {
    const actual = (await importOriginal()) as Record<string, unknown>;
    return {
        ...actual,
        useRouter: () => ({ push: mockPush, replace: mockReplace }),
        useRoute: () => mockRoute,
    };
});

vi.mock("./modules/services");
vi.mock("@/onload/loadConfig");
vi.mock("./modules/utilities");
vi.mock("@/components/Workflow/workflows.services");
vi.mock("@/composables/config");

const { server, http } = useServerMock();

const mockGetAppRoot = vi.mocked(getAppRoot);
const mockGetStateUpgradeMessages = vi.mocked(getStateUpgradeMessages);
const mockGetFilledDefaults = vi.mocked(getFilledDefaults);
const mockLoadWorkflow = vi.mocked(getWorkflowFull);
const mockGetVersions = vi.mocked(getVersions);
const mockSaveWorkflow = vi.mocked(saveWorkflow);
const mockGetModule = vi.mocked(getModule);

describe("Index", () => {
    beforeEach(() => {
        vi.spyOn(window, "requestAnimationFrame").mockImplementation(() => 0);

        mockPush.mockClear();
        mockReplace.mockClear();
        mockFlashSavedIndicator.mockClear();
        mockRoute = { query: {}, fullPath: "/" };

        // `useMagicKeys` (undo/redo shortcuts) always wraps a `Set` in `reactive()`
        // TODO: Remove this once we upgrade to Vue 3?
        suppressExpectedErrorMessages(["Vue 2 does not support reactive collection types"]);

        // return the structure expected by `fromSimple`
        mockLoadWorkflow.mockResolvedValue({ steps: {}, comments: [], tags: [] });
        mockGetVersions.mockResolvedValue([]);
        mockGetStateUpgradeMessages.mockImplementation(() => []);
        mockGetFilledDefaults.mockImplementation(() => []);
        mockGetAppRoot.mockImplementation(() => GET_APP_ROOT_PREFIX);
        mockUnprivilegedToolsRequest(server, http);
    });

    describe("default mount", () => {
        let wrapper: VueWrapper;
        let stateStore: ReturnType<typeof useWorkflowStateStore>;

        beforeEach(() => {
            const testingPinia = createTestingPinia({ createSpy: vi.fn, stubActions: false });
            setActivePinia(testingPinia);
            const datatypesStore = useDatatypesMapperStore();
            datatypesStore.datatypesMapper = testDatatypesMapper;

            stateStore = useWorkflowStateStore("workflow_id");

            wrapper = shallowMount(Index as object, {
                propsData: {
                    workflowId: "workflow_id",
                    initialVersion: 1,
                    workflowTags: ["moo", "cow"],
                    workflows: [],
                    toolbox: [],
                },
                global: localVue,
                pinia: testingPinia,
                // mock out components that have exposed methods used by Index.vue.
                stubs: editorStubs(),
            });
        });

        async function resetChanges() {
            stateStore.hasChanges = false;
            await nextTick();
        }

        it("resolves datatypes", async () => {
            const workflowGraph = wrapper.findComponent(WorkflowGraph);

            expect(workflowGraph.props("datatypesMapper")).toEqual(testDatatypesMapper);
            expect(workflowGraph.props("datatypesMapper")).not.toBeNull();
            expect(workflowGraph.props("datatypesMapper")).not.toBeUndefined();
        });

        it("does not have changes once the initial load settles", async () => {
            await flushPromises();
            expect(stateStore.hasChanges).toBeFalsy();
        });

        it("assigns a fresh id and uuid when cloning a step, including its workflow_outputs", async () => {
            await flushPromises();

            const stepStore = useWorkflowStepStore("workflow_id");
            const sourceStep = stepStore.addStep({
                type: "tool",
                label: "source label",
                name: "source step",
                content_id: "cat1",
                tool_id: "cat1",
                tool_state: {},
                input_connections: {},
                inputs: [],
                outputs: [],
                position: { left: 0, top: 0 },
                uuid: "11111111-1111-1111-1111-111111111111",
                workflow_outputs: [{ output_name: "out1", uuid: "22222222-2222-2222-2222-222222222222" }],
            });

            wrapper.findComponent(WorkflowGraph).vm.$emit("onClone", String(sourceStep.id));
            await nextTick();

            const clonedStepId = Object.keys(stepStore.steps).find((stepId) => stepId !== String(sourceStep.id))!;
            const clonedStep = stepStore.steps[clonedStepId]!;

            // The clone must not keep the source step's uuid, otherwise saving
            // the workflow fails with "Duplicate step UUID ... in request."
            expect(clonedStep.uuid).not.toBe(sourceStep.uuid);
            expect(clonedStep.label).not.toBe(sourceStep.label);

            // Nor may it keep its workflow_outputs' uuids, otherwise saving fails with
            // "Duplicate workflow output UUID ... in request." instead.
            expect(clonedStep.workflow_outputs?.[0]?.uuid).not.toBe(sourceStep.workflow_outputs?.[0]?.uuid);
        });

        it("routes to download URL and respects Galaxy prefix", async () => {
            Object.defineProperty(window, "location", {
                value: { href: "original" },
                writable: true,
            });

            wrapper.findComponent(activityBarStub).vm.$emit("activityClicked", "workflow-download");
            await flushPromises();

            expect(window.location.href).toBe(
                `${GET_APP_ROOT_PREFIX}api/workflows/workflow_id/download?format=json-download`,
            );
            expect(window.location.href).not.toBe("api/workflows/workflow_id/download?format=json-download");
        });

        it("tracks changes to annotations", async () => {
            expect(stateStore.hasChanges).toBeFalsy();

            wrapper.findComponent(WorkflowAttributes).vm.$emit("update:annotationCurrent", "original annotation");
            await nextTick();
            expect(stateStore.hasChanges).toBeTruthy();

            await resetChanges();

            // Re-emitting the same value should not mark the workflow as changed again.
            wrapper.findComponent(WorkflowAttributes).vm.$emit("update:annotationCurrent", "original annotation");
            await nextTick();
            expect(stateStore.hasChanges).toBeFalsy();

            wrapper.findComponent(WorkflowAttributes).vm.$emit("update:annotationCurrent", "new annotation");
            await nextTick();
            expect(stateStore.hasChanges).toBeTruthy();
        });

        it("tracks changes to name", async () => {
            expect(stateStore.hasChanges).toBeFalsy();

            wrapper.findComponent(WorkflowAttributes).vm.$emit("update:nameCurrent", "original name");
            await nextTick();
            expect(stateStore.hasChanges).toBeTruthy();

            await resetChanges();

            // Re-emitting the same value should not mark the workflow as changed again.
            wrapper.findComponent(WorkflowAttributes).vm.$emit("update:nameCurrent", "original name");
            await nextTick();
            expect(stateStore.hasChanges).toBeFalsy();

            wrapper.findComponent(WorkflowAttributes).vm.$emit("update:nameCurrent", "new name");
            await nextTick();
            expect(stateStore.hasChanges).toBeTruthy();
        });

        it("tracks changes to help", async () => {
            expect(stateStore.hasChanges).toBeFalsy();

            wrapper.findComponent(WorkflowAttributes).vm.$emit("update:helpCurrent", "original help");
            await nextTick();
            expect(stateStore.hasChanges).toBeTruthy();

            await resetChanges();

            // Re-emitting the same value should not mark the workflow as changed again.
            wrapper.findComponent(WorkflowAttributes).vm.$emit("update:helpCurrent", "original help");
            await nextTick();
            expect(stateStore.hasChanges).toBeFalsy();

            wrapper.findComponent(WorkflowAttributes).vm.$emit("update:helpCurrent", "new help");
            await nextTick();
            expect(stateStore.hasChanges).toBeTruthy();
        });

        it("tracks changes to logoUrl", async () => {
            expect(stateStore.hasChanges).toBeFalsy();

            wrapper.findComponent(WorkflowAttributes).vm.$emit("update:logoUrlCurrent", "http://example.com/a.png");
            await nextTick();
            expect(stateStore.hasChanges).toBeTruthy();

            await resetChanges();

            // Re-emitting the same value should not mark the workflow as changed again.
            wrapper.findComponent(WorkflowAttributes).vm.$emit("update:logoUrlCurrent", "http://example.com/a.png");
            await nextTick();
            expect(stateStore.hasChanges).toBeFalsy();

            wrapper.findComponent(WorkflowAttributes).vm.$emit("update:logoUrlCurrent", "http://example.com/b.png");
            await nextTick();
            expect(stateStore.hasChanges).toBeTruthy();
        });

        it("tracks changes to readme", async () => {
            // wait for the initial workflow load to settle before making changes.
            await flushPromises();
            expect(stateStore.hasChanges).toBeFalsy();

            wrapper.findComponent(WorkflowAttributes).vm.$emit("update:readme-active", true);
            await nextTick();

            wrapper.findComponent(ReadmeEditor).vm.$emit("update:readmeCurrent", "original readme");
            await nextTick();
            expect(stateStore.hasChanges).toBeTruthy();

            await resetChanges();

            // Re-emitting the same value should not mark the workflow as changed again.
            wrapper.findComponent(ReadmeEditor).vm.$emit("update:readmeCurrent", "original readme");
            await nextTick();
            expect(stateStore.hasChanges).toBeFalsy();

            wrapper.findComponent(ReadmeEditor).vm.$emit("update:readmeCurrent", "new readme");
            await nextTick();
            expect(stateStore.hasChanges).toBeTruthy();
        });

        it("closes the readme editor when leaving the attributes activity, but not for undo-redo", async () => {
            wrapper.findComponent(WorkflowAttributes).vm.$emit("update:readme-active", true);
            await nextTick();
            expect(wrapper.findComponent(ReadmeEditor).exists()).toBe(true);

            // Switching to the undo-redo activity is the one exception: readme stays open.
            wrapper.findComponent(activityBarStub).vm.setActiveSideBar("workflow-undo-redo");
            await nextTick();
            expect(wrapper.findComponent(ReadmeEditor).exists()).toBe(true);

            // Any other activity closes the readme editor.
            wrapper.findComponent(activityBarStub).vm.setActiveSideBar("workflow-editor-tools");
            await nextTick();
            expect(wrapper.findComponent(ReadmeEditor).exists()).toBe(false);
        });

        it("clears hasChanges after a successful save", async () => {
            mockSaveWorkflow.mockResolvedValue({ version: 1 });

            // wait for the initial workflow load to settle before making changes.
            await flushPromises();

            wrapper.findComponent(WorkflowAttributes).vm.$emit("update:annotationCurrent", "a change");
            await nextTick();
            expect(stateStore.hasChanges).toBeTruthy();

            wrapper.findComponent<typeof GButton>("#workflow-save-button").vm.$emit("click");
            await flushPromises();

            expect(mockSaveWorkflow).toHaveBeenCalled();
            expect(stateStore.hasChanges).toBeFalsy();
            expect(mockFlashSavedIndicator).toHaveBeenCalledOnce();
        });

        it("keeps edits made during a save dirty and does not show saved feedback", async () => {
            let resolveSave: (value: { version: number }) => void = () => {};
            mockSaveWorkflow.mockImplementation(
                () =>
                    new Promise<{ version: number }>((resolve) => {
                        resolveSave = resolve;
                    }),
            );
            await flushPromises();

            const workflowAttributes = wrapper.findComponent(WorkflowAttributes);
            workflowAttributes.vm.$emit("update:annotationCurrent", "submitted annotation");
            await nextTick();

            wrapper.findComponent<typeof GButton>("#workflow-save-button").vm.$emit("click");
            await nextTick();
            wrapper.findComponent(WorkflowAttributes).vm.$emit("update:annotationCurrent", "newer annotation");
            await nextTick();
            resolveSave({ version: 2 });
            await flushPromises();

            expect(mockSaveWorkflow).toHaveBeenCalledWith(
                expect.objectContaining({ annotation: "submitted annotation" }),
            );
            expect(wrapper.findComponent(WorkflowAttributes).props("annotation")).toBe("newer annotation");
            expect(stateStore.hasChanges).toBeTruthy();
            expect(mockFlashSavedIndicator).not.toHaveBeenCalled();
        });

        it("save as calls createWorkflow with the provided name and annotation", async () => {
            const createWorkflowSpy = vi
                .spyOn(Services.prototype, "createWorkflow")
                .mockResolvedValue({ id: "new_id", name: "My New Workflow", number_of_steps: 3 });
            mockSaveWorkflow.mockResolvedValue({ version: 1 });

            wrapper.findComponent(GFormInput).vm.$emit("update:modelValue", "My New Workflow");
            await wrapper.findComponent(BFormTextarea).find("textarea").setValue("A description");
            await nextTick();

            wrapper.findComponent<typeof GModal>("[data-description='save-as-modal']").vm.$emit("ok");
            await flushPromises();

            expect(createWorkflowSpy).toHaveBeenCalledWith(
                expect.objectContaining({ name: "My New Workflow", annotation: "A description" }),
            );
            // Rule out the "no name provided" fallback naming, so this is actually
            // checking that the typed-in name was used, not just any call at all.
            expect(createWorkflowSpy).not.toHaveBeenCalledWith(
                expect.objectContaining({ name: expect.stringContaining("SavedAs_") }),
            );
        });

        it("save-as field values are intact when doSaveAs runs (not cleared by close event)", async () => {
            const createWorkflowSpy = vi
                .spyOn(Services.prototype, "createWorkflow")
                .mockResolvedValue({ id: "new_id", name: "My New Workflow", number_of_steps: 1 });
            mockSaveWorkflow.mockResolvedValue({ version: 1 });

            wrapper.findComponent(GFormInput).vm.$emit("update:modelValue", "My New Workflow");
            await nextTick();

            wrapper.findComponent<typeof GModal>("[data-description='save-as-modal']").vm.$emit("ok");
            await flushPromises();

            // if fields were cleared before doSaveAs ran, name would be the "SavedAs_..." fallback
            expect(createWorkflowSpy).toHaveBeenCalledWith(expect.objectContaining({ name: "My New Workflow" }));
        });

        it("resets save-as fields when the modal is cancelled", async () => {
            wrapper.findComponent(GFormInput).vm.$emit("update:modelValue", "My New Workflow");
            await wrapper.findComponent(BFormTextarea).find("textarea").setValue("A description");

            expect(wrapper.findComponent(GFormInput).props("modelValue")).toBe("My New Workflow");

            wrapper.findComponent<typeof GModal>("[data-description='save-as-modal']").vm.$emit("cancel");
            await nextTick();

            expect(wrapper.findComponent(GFormInput).props("modelValue")).toBeNull();
            expect(wrapper.findComponent(BFormTextarea).find("textarea").element.value).toBe("");
        });

        it("prevents navigation only if hasChanges", async () => {
            expect(stateStore.hasChanges).toBeFalsy();

            const workflowAttributes = wrapper.findComponent(WorkflowAttributes);
            expect(workflowAttributes.exists()).toBe(true);
            workflowAttributes.vm.$emit("update:nameCurrent", "trigger change");
            await nextTick();

            expect(stateStore.hasChanges).toBeTruthy();
            await nextTick();

            const confirmationRequired = emittedArg(wrapper, "update:confirmation");
            expect(confirmationRequired).toBeTruthy();
        });

        describe("Messages modal", () => {
            it("shows an error when clicking Save fails, and clears it once the modal is dismissed", async () => {
                mockSaveWorkflow.mockRejectedValue(new Error("Test error message"));

                // wait for workflow to load
                await flushPromises();

                // save button is disabled initially until a change is made
                expect(wrapper.findComponent<typeof GButton>("#workflow-save-button").props("disabled")).toBe(true);

                // simulate WorkflowGraph making a change to enable the Save button
                wrapper.findComponent(WorkflowGraph).vm.$emit("onChange");
                await nextTick();

                // save button is now enabled
                expect(wrapper.findComponent<typeof GButton>("#workflow-save-button").props("disabled")).toBe(false);

                wrapper.findComponent<typeof GButton>("#workflow-save-button").vm.$emit("click");
                await flushPromises();

                const modal = wrapper.findComponent<typeof GModal>("[data-description='workflow editor error modal']");
                expect(modal.props("show")).toBe(true);
                expect(modal.props("title")).toBe("Saving workflow failed...");
                expect(modal.findComponent(GAlert).props("variant")).toBe("danger");
                // Rule out a stale/leftover title from a previous state, so this is
                // actually checking the error from *this* failed save.
                expect(modal.props("title")).not.toBe("Workflow Editor Error");
                expect(mockFlashSavedIndicator).not.toHaveBeenCalled();

                // dismissing the modal (as a user closing it would) should clear the message
                modal.vm.$emit("close");
                await nextTick();

                expect(
                    wrapper
                        .findComponent<typeof GModal>("[data-description='workflow editor error modal']")
                        .props("show"),
                ).toBe(false);
            });
        });
    });

    describe("module updates from the node inspector", () => {
        let stepStore: ReturnType<typeof useWorkflowStepStore>;
        let stateStore: ReturnType<typeof useWorkflowStateStore>;

        function moduleData(toolState: object) {
            return {
                content_id: "cat1",
                inputs: [],
                outputs: [],
                config_form: { inputs: [] },
                tool_state: toolState,
                tool_version: "1.0",
                errors: null,
            };
        }

        async function mountWithSteps(stepCount: number) {
            const testingPinia = createTestingPinia({ createSpy: vi.fn, stubActions: false });
            setActivePinia(testingPinia);
            useDatatypesMapperStore().datatypesMapper = testDatatypesMapper;
            stateStore = useWorkflowStateStore("workflow_id");
            stepStore = useWorkflowStepStore("workflow_id");
            const stubs = editorStubs();
            const wrapper = shallowMount(Index as object, {
                propsData: { workflowId: "workflow_id", initialVersion: 1, workflows: [], toolbox: [] },
                localVue,
                pinia: testingPinia,
                // render the graph's slot so the node inspector mounts for the active step
                stubs: { ...stubs, WorkflowGraph: { ...stubs.WorkflowGraph, template: "<div><slot /></div>" } },
            });
            await flushPromises();
            const stepIds = [];
            for (let i = 0; i < stepCount; i++) {
                const step = stepStore.addStep({
                    type: "tool",
                    label: `step ${i}`,
                    name: `step ${i}`,
                    content_id: "cat1",
                    tool_id: "cat1",
                    tool_state: {},
                    input_connections: {},
                    inputs: [],
                    outputs: [],
                    position: { left: 0, top: 0 },
                    workflow_outputs: [],
                });
                stepIds.push(step.id);
            }
            stateStore.activeNodeId = stepIds[0] ?? null;
            await nextTick();
            return { wrapper, stepIds };
        }

        function emitDataChanged(wrapper: VueWrapper, stepId: number, data: object) {
            wrapper.findComponent(NodeInspector).vm.$emit("dataChanged", stepId, data);
        }

        function refactoredWorkflow(label: string, version: number) {
            const step = {
                id: 0,
                type: "tool",
                label,
                name: label,
                content_id: "cat1",
                tool_id: "cat1",
                tool_state: {},
                input_connections: {},
                inputs: [],
                outputs: [],
                position: { left: 0, top: 0 },
                workflow_outputs: [],
            };
            return { name: label, annotation: "", tags: [], version, comments: [], steps: { 0: step } };
        }

        function stepLabels() {
            return Object.values(stepStore.steps).map((step) => step.label);
        }

        async function refactorTo(wrapper: VueWrapper, label: string, version: number) {
            wrapper
                .findComponent(RefactorConfirmationModal)
                .vm.$emit("onRefactor", { workflow: refactoredWorkflow(label, version) });
            await flushPromises();
        }

        it("asks to upgrade every sub-workflow step recursively", async () => {
            const nested = refactoredWorkflow("nested", 0);
            mockLoadWorkflow.mockResolvedValue({
                ...nested,
                steps: { 0: { ...nested.steps[0], type: "subworkflow", tool_id: null, content_id: "nested_workflow" } },
            });
            const { wrapper } = await mountWithSteps(0);
            wrapper.findComponent(activityBarStub).vm.$emit("activityClicked", "workflow-upgrade-subworkflows");
            await flushPromises();
            expect(wrapper.findComponent(RefactorConfirmationModal).props("refactorActions")).toEqual([
                { action_type: "upgrade_subworkflow", step: { order_index: 0 }, recursive: true },
            ]);
        });

        it("undoes and redoes refactors as unsaved changes, without losing the newest version", async () => {
            const { wrapper } = await mountWithSteps(2);
            const undoRedoStore = useUndoRedoStore("workflow_id");
            await refactorTo(wrapper, "first refactor", 2);
            expect(stepLabels()).toEqual(["first refactor"]);
            expect(stateStore.hasChanges).toBe(false);
            expect(undoRedoStore.undoStackLength).toBe(1);
            await refactorTo(wrapper, "second refactor", 3);
            expect(undoRedoStore.undoStackLength).toBe(2);

            undoRedoStore.undo();
            await nextTick();
            expect(stepLabels()).toEqual(["first refactor"]);
            expect(stateStore.hasChanges).toBe(true);
            expect(wrapper.findComponent(WorkflowGraph).exists()).toBe(true);

            undoRedoStore.undo();
            await nextTick();
            expect(stepLabels()).toEqual(["step 0", "step 1"]);

            undoRedoStore.redo();
            undoRedoStore.redo();
            await nextTick();
            expect(stepLabels()).toEqual(["second refactor"]);
        });

        it("keeps tags set after a refactor when undoing it", async () => {
            const { wrapper } = await mountWithSteps(1);
            const undoRedoStore = useUndoRedoStore("workflow_id");
            await refactorTo(wrapper, "refactored", 2);
            wrapper.findComponent(WorkflowAttributes).vm.$emit("tags", ["kept"]);

            undoRedoStore.undo();
            await nextTick();
            expect(stepLabels()).toEqual(["step 0"]);
            expect(wrapper.findComponent(WorkflowAttributes).props("tags")).toEqual(["kept"]);
        });

        it("replays edits made after a refactor when rolling the history over it", async () => {
            const { wrapper } = await mountWithSteps(1);
            const undoRedoStore = useUndoRedoStore("workflow_id");
            await refactorTo(wrapper, "refactored", 2);
            const refactor = undoRedoStore.nextUndoAction!;
            const setLabel = (label: string) => stepStore.updateStep({ ...stepStore.getStep(0)!, label });
            undoRedoStore
                .action()
                .onRun(() => setLabel("edited"))
                .onUndo(() => setLabel("refactored"))
                .apply();

            undoRedoStore.rollBackTo(refactor);
            expect(stepLabels()).toEqual(["step 0"]);

            const edit = undoRedoStore.redoActionStack[0]!;
            undoRedoStore.rollForwardTo(edit);
            expect(stepLabels()).toEqual(["edited"]);
        });

        it("skips superseded form edits and applies the latest module response", async () => {
            const { wrapper, stepIds } = await mountWithSteps(1);
            const stepId = stepIds[0]!;
            vi.useFakeTimers();
            try {
                let resolveFirst!: (data: object) => void;
                const firstResponse = new Promise((resolve) => {
                    resolveFirst = resolve;
                });
                mockGetModule.mockReset();
                mockGetModule.mockReturnValueOnce(firstResponse).mockResolvedValueOnce(moduleData({ text: "latest" }));

                emitDataChanged(wrapper, stepId, { text: "first" });
                emitDataChanged(wrapper, stepId, { text: "intermediate" });
                emitDataChanged(wrapper, stepId, { text: "latest" });
                await flushPromises();
                expect(mockGetModule).toHaveBeenCalledTimes(1);

                resolveFirst(moduleData({ text: "first" }));
                await flushPromises();
                expect(stepStore.getStep(stepId)?.tool_state).toEqual({ text: "first" });

                await vi.advanceTimersByTimeAsync(1000);
                await flushPromises();

                expect(mockGetModule).toHaveBeenCalledTimes(2);
                expect(mockGetModule).toHaveBeenLastCalledWith({ text: "latest" }, stepId, stateStore.setLoadingState);
                expect(stepStore.getStep(stepId)?.tool_state).toEqual({ text: "latest" });
            } finally {
                vi.useRealTimers();
            }
        });

        it("applies queued form edits for different steps", async () => {
            const { wrapper, stepIds } = await mountWithSteps(2);
            const [stepZero, stepOne] = stepIds as [number, number];
            vi.useFakeTimers();
            try {
                let resolveFirst!: (data: object) => void;
                const firstResponse = new Promise((resolve) => {
                    resolveFirst = resolve;
                });
                const firstEdit = { text: "first" };
                mockGetModule.mockReset();
                mockGetModule.mockImplementation((requestData) =>
                    requestData === firstEdit ? firstResponse : Promise.resolve(moduleData(requestData)),
                );

                emitDataChanged(wrapper, stepOne, firstEdit);
                emitDataChanged(wrapper, stepZero, { text: "step 0" });
                emitDataChanged(wrapper, stepOne, { text: "step 1" });

                resolveFirst(moduleData(firstEdit));
                await flushPromises();
                await vi.advanceTimersByTimeAsync(1000);
                await flushPromises();

                expect(mockGetModule).toHaveBeenCalledWith({ text: "step 0" }, stepZero, stateStore.setLoadingState);
                expect(stepStore.getStep(stepZero)?.tool_state).toEqual({ text: "step 0" });
                expect(stepStore.getStep(stepOne)?.tool_state).toEqual({ text: "step 1" });
            } finally {
                vi.useRealTimers();
            }
        });
    });

    describe("while the workflow loads", () => {
        let stateStore: ReturnType<typeof useWorkflowStateStore>;
        let resolveVersions: (versions: never[]) => void;

        /** Mounts the editor and lets loading run up to the (held) versions request. */
        async function mountWithPendingVersions() {
            mockLoadWorkflow.mockResolvedValue({
                name: "loaded name",
                annotation: "loaded annotation",
                steps: {},
                comments: [],
                tags: [],
            });
            mockGetVersions.mockReturnValue(new Promise((resolve) => (resolveVersions = resolve)));

            const testingPinia = createTestingPinia({ createSpy: vi.fn, stubActions: false });
            setActivePinia(testingPinia);
            useDatatypesMapperStore().datatypesMapper = testDatatypesMapper;
            stateStore = useWorkflowStateStore("workflow_id");
            const wrapper = shallowMount(Index as object, {
                propsData: { workflowId: "workflow_id", initialVersion: 1, workflows: [], toolbox: [] },
                global: localVue,
                pinia: testingPinia,
                stubs: editorStubs(),
            });
            await flushPromises();
            expect(wrapper.findComponent(WorkflowAttributes).props("name")).toBe("loaded name");
            return wrapper;
        }

        it("does not mark loaded attributes as unsaved changes", async () => {
            const wrapper = await mountWithPendingVersions();

            expect(stateStore.hasChanges).toBe(false);
            wrapper.findComponent(activityBarStub).vm.$emit("activityClicked", "exit");
            await flushPromises();
            expect(wrapper.findComponent(SaveChangesModal).props("showModal")).toBe(false);
            expect(mockPush).toHaveBeenCalledWith("/workflows/list");

            resolveVersions([]);
            await flushPromises();
            expect(stateStore.hasChanges).toBe(false);
        });

        it("keeps a workflow upgraded on load marked as changed", async () => {
            mockGetStateUpgradeMessages.mockImplementation(() => [
                { stepIndex: "0", name: "cat1", details: ["upgraded"], iconType: "tool", label: "" },
            ]);
            await mountWithPendingVersions();

            expect(stateStore.hasChanges).toBe(true);

            resolveVersions([]);
            await flushPromises();
            expect(stateStore.hasChanges).toBe(true);
        });

        it("shows filled defaults once loading settles, so accepting them isn't reset", async () => {
            const filled = [{ stepIndex: "0", name: "cat1", details: ["filled"], iconType: "tool", label: "" }];
            mockGetFilledDefaults.mockImplementation(() => filled);
            const wrapper = await mountWithPendingVersions();
            const modal = wrapper.findComponent(StateUpgradeModal);
            expect(modal.props("filledDefaults")).toEqual([]);

            resolveVersions([]);
            await flushPromises();
            expect(modal.props("filledDefaults")).toEqual(filled);
            expect(stateStore.hasChanges).toBe(false);

            modal.vm.$emit("accept");
            await flushPromises();
            expect(stateStore.hasChanges).toBe(true);
        });

        it("passes issues and filled defaults to the modal together, so it opens once", async () => {
            const issues = [{ stepIndex: "0", name: "cat1", details: ["upgraded"], iconType: "tool", label: "" }];
            const filled = [{ stepIndex: "0", name: "cat1", details: ["filled"], iconType: "tool", label: "" }];
            mockGetStateUpgradeMessages.mockImplementation(() => issues);
            mockGetFilledDefaults.mockImplementation(() => filled);
            const wrapper = await mountWithPendingVersions();
            const modal = wrapper.findComponent(StateUpgradeModal);
            expect(modal.props("stateMessages")).toEqual([]);
            expect(modal.props("filledDefaults")).toEqual([]);

            resolveVersions([]);
            await flushPromises();
            expect(modal.props("stateMessages")).toEqual(issues);
            expect(modal.props("filledDefaults")).toEqual(filled);
        });
    });

    describe("onNavigate", () => {
        let stateStore: ReturnType<typeof useWorkflowStateStore>;

        /** Mounts a fresh Index instance, so route state (and router.push call
         * history) never leaks between these tests. */
        async function mountForNav(propsData: Record<string, unknown> = {}) {
            const testingPinia = createTestingPinia({ createSpy: vi.fn, stubActions: false });
            setActivePinia(testingPinia);
            const datatypesStore = useDatatypesMapperStore();
            datatypesStore.datatypesMapper = testDatatypesMapper;

            const w = shallowMount(Index as object, {
                propsData: {
                    workflowId: "workflow_id",
                    initialVersion: 1,
                    workflowTags: [],
                    workflows: [],
                    toolbox: [],
                    ...propsData,
                },
                global: localVue,
                pinia: testingPinia,
                stubs: editorStubs(),
            });
            await flushPromises();

            // When `workflowId` is omitted (new temp workflow), `Index.vue` scopes
            // its stores to a randomly generated uid, not "workflow_id" — read the
            // actual id `WorkflowAttributes` was given rather than guessing it.
            const resolvedId = w.findComponent(WorkflowAttributes).props("id") as string;
            stateStore = useWorkflowStateStore(resolvedId);

            return w;
        }

        /** Marks the workflow as changed via a real user-facing event (annotation
         * update through `WorkflowAttributes`), rather than reaching into internals. */
        async function triggerHasChanges(w: VueWrapper) {
            w.findComponent(WorkflowAttributes).vm.$emit("update:annotationCurrent", "trigger change");
            await nextTick();
            expect(stateStore.hasChanges).toBeTruthy();
        }

        /** `Index.vue` never exposes `onNavigate` directly; the "exit" activity
         * routes to "/workflows/list" through it with no forceSave/appendVersion,
         * matching what these tests exercise. */
        async function triggerOnNavigateToList(w: VueWrapper) {
            w.findComponent(activityBarStub).vm.$emit("activityClicked", "exit");
        }

        beforeEach(() => {
            mockSaveWorkflow.mockReset();
            mockSaveWorkflow.mockResolvedValue({ version: 1 });
        });

        it("navigates immediately when there are no unsaved changes", async () => {
            const wrapper = await mountForNav();

            await triggerOnNavigateToList(wrapper);
            await flushPromises();

            expect(wrapper.findComponent(SaveChangesModal).props("showModal")).toBe(false);
            expect(mockSaveWorkflow).not.toHaveBeenCalled();
            expect(mockPush).toHaveBeenCalledWith("/workflows/list");
        });

        it("shows the save-changes modal instead of navigating when there are unsaved changes", async () => {
            const wrapper = await mountForNav();
            await triggerHasChanges(wrapper);

            await triggerOnNavigateToList(wrapper);
            await flushPromises();

            expect(mockPush).not.toHaveBeenCalled();
            const modal = wrapper.findComponent(SaveChangesModal);
            expect(modal.props("showModal")).toBe(true);
            expect(modal.props("navUrl")).toBe("/workflows/list");
        });

        it("does not navigate and keeps changes when the save-changes modal is cancelled", async () => {
            const wrapper = await mountForNav();
            await triggerHasChanges(wrapper);
            await triggerOnNavigateToList(wrapper);
            await nextTick();

            wrapper.findComponent(SaveChangesModal).vm.$emit("update:show-modal", false);
            await nextTick();

            expect(mockPush).not.toHaveBeenCalled();
            expect(mockSaveWorkflow).not.toHaveBeenCalled();
            expect(stateStore.hasChanges).toBeTruthy();
            expect(wrapper.findComponent(SaveChangesModal).props("showModal")).toBe(false);
        });

        it("navigates without saving when the save-changes modal's Don't Save is chosen", async () => {
            const wrapper = await mountForNav();
            await triggerHasChanges(wrapper);
            await triggerOnNavigateToList(wrapper);
            await nextTick();

            // "Don't Save": on-proceed emitted with forceSave=false, ignoreChanges=true
            wrapper.findComponent(SaveChangesModal).vm.$emit("on-proceed", "/workflows/list", false, true, false);
            await flushPromises();

            expect(mockSaveWorkflow).not.toHaveBeenCalled();
            expect(mockPush).toHaveBeenCalledWith("/workflows/list");
            expect(stateStore.hasChanges).toBeFalsy();
        });

        it("saves before navigating when the save-changes modal's Save is chosen", async () => {
            const wrapper = await mountForNav();
            mockSaveWorkflow.mockResolvedValue({ version: 2 });
            await triggerHasChanges(wrapper);
            await triggerOnNavigateToList(wrapper);
            await nextTick();

            // "Save": on-proceed emitted with forceSave=true, ignoreChanges=false
            wrapper.findComponent(SaveChangesModal).vm.$emit("on-proceed", "/workflows/list", true, false, false);
            await flushPromises();

            expect(mockSaveWorkflow).toHaveBeenCalled();
            expect(mockPush).toHaveBeenCalledWith("/workflows/list");
            expect(stateStore.hasChanges).toBeFalsy();
        });

        it("does not navigate if forced save fails", async () => {
            const wrapper = await mountForNav();
            mockSaveWorkflow.mockRejectedValue(new Error("boom"));
            await triggerHasChanges(wrapper);
            await triggerOnNavigateToList(wrapper);
            await nextTick();

            // "Save": on-proceed emitted with forceSave=true, ignoreChanges=false
            wrapper.findComponent(SaveChangesModal).vm.$emit("on-proceed", "/workflows/list", true, false, false);
            await flushPromises();

            expect(mockSaveWorkflow).toHaveBeenCalled();
            expect(mockPush).not.toHaveBeenCalled();

            // The modal latches `busy` on Save and only clears it when it is shown again,
            // so leaving it open here would disable Cancel/Don't Save/Save with no way
            // back but the close icon. It must close so the error modal is visible.
            expect(wrapper.findComponent(SaveChangesModal).props("showModal")).toBe(false);
        });

        it("appends the current version to the URL when appendVersion is true", async () => {
            const wrapper = await mountForNav();

            // "workflow-run" activity routes via `onRun()`, which calls
            // `onNavigate(..., false, false, true)` — appendVersion=true.
            wrapper.findComponent(activityBarStub).vm.$emit("activityClicked", "workflow-run");
            await flushPromises();

            expect(mockPush).toHaveBeenCalledWith(expect.stringContaining("&version="));
        });

        it("creates (rather than just saving) a new temp workflow when forced to save on navigate", async () => {
            // no workflowId prop => isNewTempWorkflow is true
            const wrapper = await mountForNav({ workflowId: undefined });
            const createWorkflowSpy = vi
                .spyOn(Services.prototype, "createWorkflow")
                .mockResolvedValue({ id: "new_id", name: "Unnamed Workflow", number_of_steps: 0 });
            mockSaveWorkflow.mockClear();

            await triggerHasChanges(wrapper);
            await triggerOnNavigateToList(wrapper);
            await nextTick();

            // "Save": on-proceed emitted with forceSave=true, ignoreChanges=false
            wrapper.findComponent(SaveChangesModal).vm.$emit("on-proceed", "/workflows/list", true, false, false);
            await flushPromises();

            // onCreate() is used (not a plain onSave()) to persist the brand-new workflow;
            // onCreate() itself calls routeToWorkflow(), which does its own follow-up save
            // once the workflow has a real id, so saveWorkflow is expected to run after create.
            expect(createWorkflowSpy).toHaveBeenCalled();
            expect(mockPush).toHaveBeenCalledWith("/workflows/list");
            expect(mockFlashSavedIndicator).toHaveBeenCalledOnce();
        });

        it("emits forceReload instead of pushing when navigating to the exact current route", async () => {
            mockRoute = { query: {}, fullPath: "/workflows/list" };
            const wrapper = await mountForNav();

            await triggerOnNavigateToList(wrapper);
            await flushPromises();

            expect(mockPush).not.toHaveBeenCalled();
            expect(wrapper.emitted("forceReload")).toBeTruthy();
        });

        it("does not emit forceReload when navigating to a different route", async () => {
            mockRoute = { query: {}, fullPath: "/workflows/edit" };
            const wrapper = await mountForNav();

            await triggerOnNavigateToList(wrapper);
            await flushPromises();

            expect(wrapper.emitted("forceReload")).toBeFalsy();
        });

        it("createNewWorkflow routes through onNavigate and its unsaved-changes guard", async () => {
            const wrapper = await mountForNav();

            // "workflow-create" activity routes via `createNewWorkflow()`, which
            // calls `onNavigate("/workflows/edit")` with no unsaved changes.
            wrapper.findComponent(activityBarStub).vm.$emit("activityClicked", "workflow-create");
            await flushPromises();

            expect(mockPush).toHaveBeenCalledWith("/workflows/edit");
        });
    });

    describe("AI report button", () => {
        const AI_REPORT_TITLE = "Generate AI GalaxyAI report based on the workflow and its expected results";

        beforeEach(() => {
            resetMockConfig();
        });

        /** Mounts the editor with the report editor open, rendering its `buttons` slot. */
        async function mountReportEditor() {
            const testingPinia = createTestingPinia({ createSpy: vi.fn, stubActions: false });
            setActivePinia(testingPinia);
            useDatatypesMapperStore().datatypesMapper = testDatatypesMapper;

            const wrapper = shallowMount(Index as object, {
                propsData: {
                    workflowId: "workflow_id",
                    initialVersion: 1,
                    workflowTags: [],
                    workflows: [],
                    toolbox: [],
                },
                global: localVue,
                pinia: testingPinia,
                stubs: {
                    ...editorStubs(),
                    MarkdownEditor: { template: `<div><slot name="buttons" /></div>` },
                },
            });
            await flushPromises();
            (wrapper.findComponent(activityBarStub).vm as unknown as { activeSideBar: string }).activeSideBar =
                "workflow-editor-report";
            await nextTick();
            return wrapper;
        }

        function reportButtonTitles(wrapper: VueWrapper) {
            return wrapper.findAllComponents(GButtonComponent).map((b) => b.attributes("title"));
        }

        it("shows the AI report button when an LLM is configured", async () => {
            setMockConfig({ llm_api_configured: true });
            const wrapper = await mountReportEditor();
            expect(reportButtonTitles(wrapper)).toContain(AI_REPORT_TITLE);
        });

        it("hides the AI report button when no LLM is configured", async () => {
            setMockConfig({ llm_api_configured: false });
            const wrapper = await mountReportEditor();
            // The report editor's other buttons still render.
            expect(reportButtonTitles(wrapper)).toContain("Return to Workflow");
            expect(reportButtonTitles(wrapper)).not.toContain(AI_REPORT_TITLE);
        });
    });
});
