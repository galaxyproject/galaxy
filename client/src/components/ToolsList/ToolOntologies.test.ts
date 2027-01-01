import { getLocalVue, injectTestRouter } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { createPinia, setActivePinia } from "pinia";
import { describe, expect, it } from "vitest";

import { type ToolSection, useToolStore } from "@/stores/toolStore";

import ToolOntologies from "./ToolOntologies.vue";

const localVue = getLocalVue();
const router = injectTestRouter(localVue);

const SUGGESTION = '[data-description="did you mean suggestion"]';

function ontology(id: string, name: string) {
    return { model_class: "ToolSection", id, name, tools: ["tool_1"] } as unknown as ToolSection;
}

async function mountOntologies() {
    const pinia = createPinia();
    setActivePinia(pinia);

    const toolStore = useToolStore();
    toolStore.toolSections = {
        "ontology:edam_operations": { operation_1: ontology("operation_1", "Filtering") },
        "ontology:edam_topics": { topic_1: ontology("topic_1", "Sequencing") },
    };

    const wrapper = mount(ToolOntologies as object, { pinia, localVue, router, attachTo: document.body });
    await flushPromises();
    return wrapper;
}

describe("ToolOntologies short filter", () => {
    it("shows a polite notice while the filter is too short", async () => {
        const wrapper = await mountOntologies();
        const input = wrapper.find('input[placeholder="Filter ontologies"]');

        await input.setValue("fi");
        await flushPromises();

        const notice = wrapper.find(".alert-info");
        expect(notice.text()).toBe("Search term is too short");
        expect(notice.attributes("role")).toBe("status");

        await input.setValue("fil");
        await flushPromises();

        expect(wrapper.find(".alert-info").exists()).toBe(false);
        wrapper.unmount();
    });
});

describe("ToolOntologies spelling suggestion", () => {
    it("applies the suggestion and moves focus back to the filter input", async () => {
        const wrapper = await mountOntologies();
        const input = wrapper.find('input[placeholder="Filter ontologies"]');

        await input.setValue("Filtring");
        await flushPromises();

        const suggestion = wrapper.find(SUGGESTION);
        expect(suggestion.exists()).toBe(true);
        (suggestion.element as HTMLElement).focus();
        expect(document.activeElement).toBe(suggestion.element);

        await suggestion.trigger("click");
        await flushPromises();

        expect((input.element as HTMLInputElement).value).toBe("filtering");
        expect(wrapper.find(SUGGESTION).exists()).toBe(false);
        expect(document.activeElement).toBe(input.element);
        wrapper.unmount();
    });
});
