import { createTestingPinia } from "@pinia/testing";
import { getLocalVue, withPlugins } from "@tests/vitest/helpers";
import { mount, type VueWrapper } from "@vue/test-utils";
import { setActivePinia } from "pinia";
import { describe, expect, it, vi } from "vitest";
import { h } from "vue";

import SampleSheetWizard from "./SampleSheetWizard.vue";

vi.mock("./sheet/SampleSheetGrid.vue", () => ({
    default: {
        name: "SampleSheetGrid",
        props: ["initialElements"],
        render: () => h("div"),
    },
}));

const localVue = getLocalVue(true);

const BASE = "https://zenodo.org/records/13987631/files";
const SAMPLES = ["SRR5085167", "SRR5085168", "SRR5085169", "SRR5085170"];

function forwardUri(sample: string) {
    return `${BASE}/${sample}_forward.fastqsanger.gz`;
}

function reverseUri(sample: string) {
    return `${BASE}/${sample}_reverse.fastqsanger.gz`;
}

function mountWizard() {
    const pinia = createTestingPinia({
        createSpy: vi.fn,
        initialState: {
            historyStore: {
                storedCurrentHistoryId: "history-1",
                storedHistories: { "history-1": { id: "history-1" } },
            },
        },
    });
    setActivePinia(pinia);
    return mount(SampleSheetWizard as object, {
        props: {
            collectionType: "sample_sheet:paired",
            fileSourcesConfigured: false,
            extendedCollectionType: { columnDefinitions: [] },
        },
        global: withPlugins(localVue, pinia),
    });
}

async function clickNext(wrapper: VueWrapper) {
    await wrapper.find(".go-next-btn").trigger("click");
}

async function pasteTable(wrapper: VueWrapper, content: string) {
    await wrapper.find("[data-import-source-from='pasted_table']").trigger("click");
    await clickNext(wrapper);
    await wrapper.find(".paste-data textarea").setValue(content);
    await clickNext(wrapper);
}

function gridInitialElements(wrapper: VueWrapper) {
    const grid = wrapper.findComponent({ name: "SampleSheetGrid" });
    expect(grid.exists()).toBe(true);
    return grid.props("initialElements");
}

describe("SampleSheetWizard", () => {
    it("fills the sheet with pairs found by custom auto-pairing filters", async () => {
        const wrapper = mountWizard();
        const uris = SAMPLES.flatMap((sample) => [forwardUri(sample), reverseUri(sample)]);
        await pasteTable(wrapper, uris.join("\n"));

        expect(wrapper.find("[data-description='auto pairing']").exists()).toBe(true);
        const filterInputs = wrapper.findAll("[data-description='auto pairing'] input");
        await filterInputs[0]!.setValue("_forward");
        await filterInputs[1]!.setValue("_reverse");
        expect(wrapper.find(".summary-text").text()).toContain("Auto-matched 4 pair(s)");
        await clickNext(wrapper);

        expect(gridInitialElements(wrapper)).toEqual(
            SAMPLES.map((sample) => [forwardUri(sample), reverseUri(sample), sample]),
        );

        await wrapper.find(".go-back-btn").trigger("click");
        expect(wrapper.find("[data-description='auto pairing']").exists()).toBe(true);
        expect(wrapper.find(".summary-text").text()).toContain("Auto-matched 4 pair(s)");
    });

    it("fills the sheet with a pasted two-column table as is", async () => {
        const wrapper = mountWizard();
        const rows = SAMPLES.map((sample) => `${forwardUri(sample)}\t${reverseUri(sample)}`);
        await pasteTable(wrapper, rows.join("\n"));

        expect(gridInitialElements(wrapper)).toEqual(SAMPLES.map((sample) => [forwardUri(sample), reverseUri(sample)]));
    });
});
