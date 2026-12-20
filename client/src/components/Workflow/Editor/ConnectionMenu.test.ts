import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it } from "vitest";
import { nextTick } from "vue";

import { testDatatypesMapper } from "@/components/Datatypes/test_fixtures";
import { useUndoRedoStore } from "@/stores/undoRedoStore";
import { useConnectionStore } from "@/stores/workflowConnectionStore";
import { useWorkflowStepStore } from "@/stores/workflowStepStore";

import { type InputTerminals, type OutputTerminals, terminalFactory } from "./modules/terminals";
import { simpleSteps } from "./test_fixtures";

import ConnectionMenu from "./ConnectionMenu.vue";

const localVue = getLocalVue();

describe("ConnectionMenu", () => {
    let pinia: ReturnType<typeof createPinia>;
    let stores: Parameters<typeof terminalFactory>[3];
    let connectionStore: ReturnType<typeof useConnectionStore>;

    beforeEach(() => {
        pinia = createPinia();
        setActivePinia(pinia);
        const stepStore = useWorkflowStepStore("mock-workflow");
        connectionStore = useConnectionStore("mock-workflow");
        const undoRedoStore = useUndoRedoStore("mock-workflow");
        stores = { connectionStore, stepStore, undoRedoStore } as typeof stores;
        Object.values(simpleSteps).map((step) => stepStore.addStep(step));
    });

    function mountMenu(terminal: OutputTerminals | InputTerminals) {
        return mount(ConnectionMenu as any, {
            props: { terminal },
            global: { ...localVue, provide: { workflowId: "mock-workflow" } },
            pinia,
            attachTo: document.body,
        });
    }

    function items(wrapper: ReturnType<typeof mountMenu>) {
        return wrapper.findAll("[role='menuitem']").map((item) => item.text());
    }

    // the second step has an empty label, and goes by the name of its tool
    it("lists the inputs an output is connected to", () => {
        const output = terminalFactory(0, simpleSteps["0"]!.outputs[0]!, testDatatypesMapper, stores);
        const wrapper = mountMenu(output as OutputTerminals);
        expect(items(wrapper)).toEqual(["Disconnect from input in step 2: Cut"]);
    });

    it("disconnects an input from its output and connects it again", async () => {
        const input = terminalFactory(1, simpleSteps["1"]!.inputs[0]!, testDatatypesMapper, stores);
        const wrapper = mountMenu(input as InputTerminals);
        expect(items(wrapper)).toEqual(["Disconnect from output of step 1: data input"]);

        await wrapper.find("[role='menuitem']").trigger("click");
        await nextTick();
        expect(connectionStore.connections).toHaveLength(0);
        expect(items(wrapper)).toEqual(["Connect to output of step 1: data input"]);

        await wrapper.find("[role='menuitem']").trigger("click");
        await nextTick();
        expect(connectionStore.connections).toHaveLength(1);
        expect(items(wrapper)).toEqual(["Disconnect from output of step 1: data input"]);
    });

    it("says so when an input has nothing to connect to", async () => {
        const input = terminalFactory(1, simpleSteps["1"]!.inputs[0]!, testDatatypesMapper, stores) as InputTerminals;
        input.disconnect(input.connections[0]!);
        useWorkflowStepStore("mock-workflow").removeStep(0);
        const wrapper = mountMenu(input);
        expect(items(wrapper)).toEqual(["No compatible output found in workflow"]);
    });
});
