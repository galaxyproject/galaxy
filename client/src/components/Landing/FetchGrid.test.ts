import { createTestingPinia } from "@pinia/testing";
import { getLocalVue, withPlugins } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { defineComponent, h } from "vue";

import { useServerMock } from "@/api/client/__mocks__";
import type { AnyFetchTarget } from "@/api/tools";

import FetchGrid from "./FetchGrid.vue";
import DataFetchRequestParameter from "@/components/JobParameters/DataFetchRequestParameter.vue";

vi.mock("ag-grid-vue3", () => ({
    AgGridVue: defineComponent({
        name: "AgGridVue",
        props: { rowData: { type: Array, default: () => [] }, columnDefs: { type: Array, default: () => [] } },
        emits: ["cellValueChanged"],
        render() {
            return h("div", JSON.stringify(this.rowData));
        },
    }),
}));

const localVue = getLocalVue(true);

const { server, http } = useServerMock();
beforeEach(() => {
    server.use(
        http.get("/api/configuration", ({ response }) => response(200).json({})),
        http.get("/api/genomes", ({ response }) => response(200).json([])),
        http.get("/api/datatypes", ({ response }) => response(200).json([])),
    );
});

function urlTarget(url: string): AnyFetchTarget {
    return {
        destination: { type: "hdas" },
        elements: [{ src: "url", url, ext: "txt" }],
    } as unknown as AnyFetchTarget;
}

describe("FetchGrid", () => {
    it("drops edited rows when replaced by an unsupported target and recovers for supported targets", async () => {
        const pinia = createTestingPinia({ createSpy: vi.fn, stubActions: false });
        setActivePinia(pinia);
        const wrapper = mount(FetchGrid, {
            props: { target: urlTarget("http://example.com/a.txt") },
            global: withPlugins(localVue, pinia),
            attachTo: document.body,
        });
        await flushPromises();
        await vi.waitFor(() => expect(wrapper.findComponent({ name: "AgGridVue" }).exists()).toBe(true));
        const oldGrid = wrapper.findComponent({ name: "AgGridVue" });
        expect(oldGrid.exists()).toBe(true);
        const rows = oldGrid.props("rowData");
        oldGrid.vm.$emit("cellValueChanged", {});
        await flushPromises();
        const unsupported = {
            destination: { type: "hdas" },
            elements_from: "https://example.com/archive.zip",
            src: "url",
        } as unknown as AnyFetchTarget;
        await wrapper.setProps({ target: unsupported });
        await flushPromises();
        expect(wrapper.findComponent({ name: "AgGridVue" }).exists()).toBe(false);
        expect(wrapper.findComponent(DataFetchRequestParameter).props("parameterValue")).toEqual(unsupported);
        // Even a late event from the discarded table must never serialize its old URLs.
        oldGrid.vm.$emit("cellValueChanged", {});
        expect((wrapper.vm as unknown as { asTarget: () => AnyFetchTarget }).asTarget()).toEqual(unsupported);
        await wrapper.setProps({ target: urlTarget("http://example.com/new.txt") });
        await flushPromises();
        await vi.waitFor(() => expect(wrapper.text()).toContain("http://example.com/new.txt"));
        expect(wrapper.text()).not.toContain("http://example.com/a.txt");
        expect(wrapper.findComponent({ name: "AgGridVue" }).props("rowData")).not.toBe(rows);
        wrapper.unmount();
    });
    it("gives the grid a fresh row array for each new target", async () => {
        const pinia = createTestingPinia({ createSpy: vi.fn, stubActions: false });
        setActivePinia(pinia);
        const wrapper = mount(FetchGrid, {
            props: { target: urlTarget("http://example.com/a.txt") },
            global: withPlugins(localVue, pinia),
            attachTo: document.body,
        });
        await flushPromises();
        await vi.waitFor(() => expect(wrapper.text()).toContain("http://example.com/a.txt"));

        const grid = wrapper.findComponent({ name: "AgGridVue" });
        let previousRows = grid.props("rowData");
        for (const url of ["http://example.com/b.txt", "http://example.com/c.txt"]) {
            await wrapper.setProps({ target: urlTarget(url) });
            await flushPromises();
            await vi.waitFor(() => expect(wrapper.text()).toContain(url));
            const rows = grid.props("rowData");
            expect(rows).not.toBe(previousRows);
            previousRows = rows;
        }
        wrapper.unmount();
    });
    it("keeps the collection name, deferred flags and stored hashes once the table is edited", async () => {
        const pinia = createTestingPinia({ createSpy: vi.fn, stubActions: false });
        setActivePinia(pinia);
        // The shape of a claimed landing: Galaxy has already turned MD5 into a hashes list.
        const target = {
            destination: { type: "hdca" },
            collection_type: "list",
            name: "ANVIL_T2T_CHRY",
            elements: [
                {
                    src: "url",
                    name: "a.bam",
                    url: "https://example.com/a.bam",
                    deferred: true,
                    hashes: [{ hash_function: "MD5", hash_value: "aa11" }],
                },
            ],
        } as unknown as AnyFetchTarget;
        const wrapper = mount(FetchGrid, {
            props: { target },
            global: withPlugins(localVue, pinia),
            attachTo: document.body,
        });
        await flushPromises();
        await vi.waitFor(() => expect(wrapper.findComponent({ name: "AgGridVue" }).exists()).toBe(true));
        const grid = wrapper.findComponent({ name: "AgGridVue" });
        (grid.props("rowData") as any[])[0].url = "https://example.com/moved.bam";
        grid.vm.$emit("cellValueChanged", {});
        await flushPromises();

        const edited = (wrapper.vm as unknown as { asTarget: () => any }).asTarget();
        expect(edited.name).toEqual("ANVIL_T2T_CHRY");
        expect(edited.elements[0]).toMatchObject({
            url: "https://example.com/moved.bam",
            deferred: true,
            hashes: [{ hash_function: "MD5", hash_value: "aa11" }],
        });
        wrapper.unmount();
    });

    // The rebuild finds nested elements by identifier and the server drops paired elements not named
    // forward/reverse, so an edit there could merge or lose datasets without an error.
    it.each([
        ["list:paired", ["list_identifiers", "paired_identifier"]],
        ["list:list", ["list_identifiers", "list_identifiers_1"]],
        ["paired", ["paired_identifier"]],
    ])("makes the identifier columns of a %s read-only", async (collectionType, identifierFields) => {
        const pinia = createTestingPinia({ createSpy: vi.fn, stubActions: false });
        setActivePinia(pinia);
        const leaves = [
            { src: "url", name: "forward", url: "https://example.com/f.fq" },
            { src: "url", name: "reverse", url: "https://example.com/r.fq" },
        ];
        const elements = collectionType === "paired" ? leaves : [{ name: "sample1", elements: leaves }];
        const target = {
            destination: { type: "hdca" },
            collection_type: collectionType,
            name: "reads",
            elements,
        } as unknown as AnyFetchTarget;
        const wrapper = mount(FetchGrid, {
            props: { target },
            global: withPlugins(localVue, pinia),
            attachTo: document.body,
        });
        await flushPromises();
        await vi.waitFor(() => expect(wrapper.findComponent({ name: "AgGridVue" }).exists()).toBe(true));

        const columnDefs = wrapper.findComponent({ name: "AgGridVue" }).props("columnDefs") as any[];
        const identifierColumns = columnDefs.filter((column) => identifierFields.includes(column.field));
        expect(identifierColumns).toHaveLength(identifierFields.length);
        identifierColumns.forEach((column) => expect(column.editable).toBe(false));
        expect(columnDefs.find((column) => column.field === "url").editable).not.toBe(false);
        wrapper.unmount();
    });

    it("keeps a sample sheet's columns, rows and collection tags once the table is edited", async () => {
        const pinia = createTestingPinia({ createSpy: vi.fn, stubActions: false });
        setActivePinia(pinia);
        const columnDefinitions = [{ name: "drs_uri", type: "string", optional: true }];
        const target = {
            destination: { type: "hdca" },
            collection_type: "sample_sheet",
            name: "ENCORE",
            tags: ["name:phs003018"],
            column_definitions: columnDefinitions,
            rows: { "a.bam": ["drs://drs.anv0:v2_aa"] },
            elements: [{ src: "url", name: "a.bam", url: "https://example.com/a.bam" }],
        } as unknown as AnyFetchTarget;
        const wrapper = mount(FetchGrid, {
            props: { target },
            global: withPlugins(localVue, pinia),
            attachTo: document.body,
        });
        await flushPromises();
        await vi.waitFor(() => expect(wrapper.findComponent({ name: "AgGridVue" }).exists()).toBe(true));
        const grid = wrapper.findComponent({ name: "AgGridVue" });
        const sheetColumn = (grid.props("columnDefs") as any[]).find((column) => column.headerName === "drs_uri");
        expect(sheetColumn).toMatchObject({ field: "sample_sheet_column_0", editable: false });
        (grid.props("rowData") as any[])[0].list_identifiers = "renamed.bam";
        grid.vm.$emit("cellValueChanged", {});
        await flushPromises();

        // The row format itself is covered in fetchModels.test.ts; here, that the component keeps it all.
        const edited = (wrapper.vm as unknown as { asTarget: () => any }).asTarget();
        expect(edited).toMatchObject({ collection_type: "sample_sheet", name: "ENCORE", tags: ["name:phs003018"] });
        expect(edited.rows).toBeUndefined();
        expect(edited.elements[0]).toMatchObject({ name: "renamed.bam", row: ["drs://drs.anv0:v2_aa"] });
        wrapper.unmount();
    });
});
