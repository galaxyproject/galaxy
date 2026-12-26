import { shallowMount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { createPinia, setActivePinia } from "pinia";
import { expect, it, vi } from "vitest";
import { ref } from "vue";

import { DatatypesMapperModel } from "@/components/Datatypes/model";
import { useWorkflowStateStore } from "@/stores/workflowEditorStateStore";
import { useWorkflowStepStore } from "@/stores/workflowStepStore";

import { fromSimple } from "./modules/model";
import { createTestStep } from "./test_fixtures";

import WorkflowGraph from "./WorkflowGraph.vue";

type Workflow = Parameters<typeof fromSimple>[1];

const layout = vi.hoisted(() => ({ resolve: (_positions: unknown) => {} }));

vi.mock("@/components/Workflow/Editor/modules/layout", () => ({
    autoLayout: () => new Promise((resolve) => (layout.resolve = resolve)),
}));
// jsdom has no layout, so the canvas gets a fixed size
vi.mock("@vueuse/core", async (importOriginal) => {
    const { ref } = await import("vue");
    const bounding = { width: ref(1000), height: ref(600), left: ref(0), top: ref(0), x: ref(0), y: ref(0) };
    return { ...(await importOriginal<object>()), useElementBounding: () => ({ ...bounding, update: () => {} }) };
});

it("centers the scroll target of a workflow without positions where its first layout puts it", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const steps = Object.fromEntries([0, 1].map((id) => [id, { ...createTestStep(id), position: undefined }]));
    await fromSimple("wf", { steps, comments: [], report: { markdown: "" } } as unknown as Workflow);
    const stateStore = useWorkflowStateStore("wf");

    const datatypesMapper = new DatatypesMapperModel({
        datatypes: [],
        datatypes_mapping: { ext_to_class_name: {}, class_to_classes: {} },
    });
    const wrapper = shallowMount(WorkflowGraph as object, {
        props: { steps: useWorkflowStepStore("wf").steps, datatypesMapper, scrollToId: 1 },
        global: { plugins: [pinia], provide: { workflowId: ref("wf") } },
    });
    for (const id of [0, 1]) {
        stateStore.setStepPosition(id, { width: 200, height: 100 } as Parameters<typeof stateStore.setStepPosition>[1]);
    }
    await flushPromises();
    expect(wrapper.emitted("scrollTo")).toBeUndefined();

    layout.resolve({
        steps: [
            { id: "0", x: 0, y: 0 },
            { id: "1", x: 3000, y: 2000 },
        ],
        comments: [],
    });
    await flushPromises();
    expect(wrapper.emitted("scrollTo")).toHaveLength(1);
    // canvas center (500, 300) minus the step's center (3100, 2050)
    expect(stateStore.position).toEqual([-2600, -1750]);
});
