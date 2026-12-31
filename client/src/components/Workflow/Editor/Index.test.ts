import { expect, jest } from "@jest/globals";
import { createTestingPinia } from "@pinia/testing";
import { shallowMount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { PiniaVuePlugin, setActivePinia } from "pinia";
import { getLocalVue, mockUnprivilegedToolsRequest } from "tests/jest/helpers";

import { useServerMock } from "@/api/client/__mocks__";
import { testDatatypesMapper } from "@/components/Datatypes/test_fixtures";
import { getWorkflowFull } from "@/components/Workflow/workflows.services";
import { getAppRoot } from "@/onload/loadConfig";
import { useDatatypesMapperStore } from "@/stores/datatypesMapperStore";

import { getModule, getVersions, saveWorkflow } from "./modules/services";
import { getStateUpgradeMessages } from "./modules/utilities";

import Index from "./Index.vue";

const localVue = getLocalVue();
localVue.use(PiniaVuePlugin);

jest.mock("components/Datatypes/factory");
jest.mock("./modules/services");
jest.mock("layout/modal");
jest.mock("onload/loadConfig");
jest.mock("./modules/utilities");
jest.mock("@/components/Workflow/workflows.services");

jest.mock("app");

const { server, http } = useServerMock();

const mockGetAppRoot = getAppRoot as jest.Mocked<typeof getAppRoot>;
const mockGetStateUpgradeMessages = getStateUpgradeMessages as jest.Mock<typeof getStateUpgradeMessages>;
const mockLoadWorkflow = getWorkflowFull as jest.Mocked<typeof getWorkflowFull>;
const MockGetVersions = getVersions as jest.Mocked<typeof getVersions>;
const mockGetModule = getModule as jest.Mock<typeof getModule>;
const mockSaveWorkflow = saveWorkflow as jest.Mock<typeof saveWorkflow>;

describe("Index", () => {
    let wrapper: any; // don't know how to add type hints here, see https://github.com/vuejs/vue-test-utils/issues/255

    beforeEach(() => {
        const testingPinia = createTestingPinia();
        setActivePinia(testingPinia);
        const datatypesStore = useDatatypesMapperStore();
        datatypesStore.datatypesMapper = testDatatypesMapper;
        mockLoadWorkflow.mockResolvedValue({ steps: {} });
        MockGetVersions.mockResolvedValue([]);
        mockGetStateUpgradeMessages.mockImplementation(() => []);
        mockGetAppRoot.mockImplementation(() => "prefix/");
        Object.defineProperty(window, "onbeforeunload", {
            value: null,
            writable: true,
        });
        mockUnprivilegedToolsRequest(server, http);
        wrapper = shallowMount(Index as object, {
            propsData: {
                workflowId: "workflow_id",
                initialVersion: 1,
                workflowTags: ["moo", "cow"],
                workflows: [],
                toolbox: [],
            },
            localVue,
            pinia: testingPinia,
            // mock out components that have exposed methods used by Index.vue.
            stubs: {
                ActivityBar: {
                    template: "<div />",
                    methods: {
                        isActiveSideBar(name: string) {
                            return name === "workflow-editor-tools";
                        },
                    },
                    expose: ["isActiveSideBar"],
                },
                WorkflowGraph: {
                    template: "<div />",
                    methods: {
                        fitWorkflow() {},
                    },
                    expose: ["fitWorkflow"],
                },
            },
        });
    });

    async function resetChanges() {
        wrapper.vm.hasChanges = false;
        await wrapper.vm.$nextTick();
    }

    it("resolves datatypes", async () => {
        expect(wrapper.datatypesMapper).not.toBeNull();
        expect(wrapper.datatypes).not.toBeNull();
    });

    it("routes to download URL and respects Galaxy prefix", async () => {
        Object.defineProperty(window, "location", {
            value: "original",
            writable: true,
        });
        wrapper.vm.onDownload();
        expect(window.location).toBe("prefix/api/workflows/workflow_id/download?format=json-download");
    });

    it("tracks changes to annotations", async () => {
        expect(wrapper.vm.hasChanges).toBeFalsy();
        wrapper.vm.annotation = "original annotation";
        await wrapper.vm.$nextTick();
        expect(wrapper.vm.hasChanges).toBeTruthy();

        resetChanges();

        wrapper.vm.annotation = "original annotation";
        await wrapper.vm.$nextTick();
        expect(wrapper.vm.hasChanges).toBeFalsy();

        wrapper.vm.annotation = "new annotation";
        await wrapper.vm.$nextTick();
        expect(wrapper.vm.hasChanges).toBeTruthy();
    });

    it("tracks changes to name", async () => {
        expect(wrapper.hasChanges).toBeFalsy();
        wrapper.vm.name = "original name";
        await wrapper.vm.$nextTick();
        expect(wrapper.vm.hasChanges).toBeTruthy();

        resetChanges();

        wrapper.vm.name = "original name";
        await wrapper.vm.$nextTick();
        expect(wrapper.vm.hasChanges).toBeFalsy();

        wrapper.vm.name = "new name";
        await wrapper.vm.$nextTick();
        expect(wrapper.vm.hasChanges).toBeTruthy();
    });

    it("prevents navigation only if hasChanges", async () => {
        expect(wrapper.vm.hasChanges).toBeFalsy();
        await wrapper.vm.onChange();
        const confirmationRequired = wrapper.emitted()["update:confirmation"][0][0];
        expect(confirmationRequired).toBeTruthy();
    });

    it("applies pending node form edits before it saves", async () => {
        const events: string[] = [];
        mockGetModule.mockImplementation(async (requestData: any) => ({ tool_state: requestData.inputs }));
        mockSaveWorkflow.mockImplementation(async () => {
            events.push("save");
            return {};
        });
        jest.spyOn(wrapper.vm.stepActions, "updateStep").mockImplementation((_id: any, step: any) => {
            events.push(`update step to max ${step.tool_state.max}`);
        });
        // wait for the workflow to load, it uses the same queue as the node form edits
        await flushPromises();
        wrapper.vm.name = "workflow name";

        // the queue is in its throttle period after the load: the edits wait, and the second replaces the first
        wrapper.vm.onSetData(0, { inputs: { max: "3" } });
        wrapper.vm.onSetData(0, { inputs: { max: "3.14" } });
        await wrapper.vm.onSave();

        expect(events).toEqual(["update step to max 3.14", "save"]);
    });
});
