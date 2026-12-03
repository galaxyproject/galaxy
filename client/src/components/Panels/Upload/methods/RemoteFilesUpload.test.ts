import { createTestRouter } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ref } from "vue";

import { browseRemoteFiles, fetchFileSources } from "@/api/remoteFiles";

import { getUploadMethod } from "../uploadMethodRegistry";

import RemoteFilesUpload from "./RemoteFilesUpload.vue";

vi.mock("@/composables/upload/uploadDefaults", () => ({
    useUploadDefaults: () => ({
        effectiveExtensions: ref([]),
        listDbKeys: ref([]),
        configurationsReady: ref(true),
        createItemDefaults: () => ({
            extension: "auto",
            dbkey: "?",
            spaceToTab: false,
            toPosixLines: false,
            autoDecompress: true,
        }),
    }),
}));

vi.mock("@/composables/fileSources", () => ({
    useFileSources: () => ({
        supportsPagination: () => false,
        supportsSearch: () => false,
    }),
}));

vi.mock("@/api/remoteFiles", () => ({
    fetchFileSources: vi.fn(async () => [
        { id: "source", label: "Test Source", doc: "", uri_root: "gxfiles://source" },
    ]),
    browseRemoteFiles: vi.fn(async () => ({
        entries: [
            { class: "Directory", name: "subdir", uri: "gxfiles://source/subdir", path: "subdir" },
            { class: "File", name: "a.txt", uri: "gxfiles://source/a.txt", path: "a.txt", size: 1, ctime: "" },
            { class: "File", name: "b.txt", uri: "gxfiles://source/b.txt", path: "b.txt", size: 1, ctime: "" },
        ],
        totalMatches: 3,
    })),
}));

const SELECT_ALL = 'input[data-test-id="remote-files-select-all"]';
const ROW_BOX = 'input[data-test-id="remote-files-browser-item-checkbox"]';

async function mountAtRoot() {
    const wrapper = mount(RemoteFilesUpload, {
        props: { method: getUploadMethod("remote-files")!, targetHistoryId: "hist_1", transient: true },
        global: { plugins: [createPinia(), createTestRouter()] },
    });
    await flushPromises();
    return wrapper;
}

async function mountInSource() {
    const wrapper = await mountAtRoot();
    await wrapper
        .findAll("tbody tr")
        .find((row) => row.text().includes("Test Source"))!
        .trigger("click");
    await flushPromises();
    return wrapper;
}

function boxState(wrapper: Awaited<ReturnType<typeof mountInSource>>, selector: string) {
    const input = wrapper.find(selector).element as HTMLInputElement;
    return { checked: input.checked, indeterminate: input.indeterminate };
}

function rowStates(wrapper: Awaited<ReturnType<typeof mountInSource>>) {
    return wrapper.findAll(ROW_BOX).map((box) => (box.element as HTMLInputElement).checked);
}

describe("RemoteFilesUpload search bar", () => {
    beforeEach(() => {
        setActivePinia(createPinia());
    });

    // Selenium waits on `.search-bar-container:not([data-busy])`, so the
    // attribute has to be absent, not "false", once loading finishes.
    it("drops data-busy once the listing has loaded", async () => {
        const wrapper = await mountInSource();
        const container = wrapper.find(".search-bar-container");
        expect(container.exists()).toBe(true);
        expect(container.attributes("data-busy")).toBeUndefined();
        expect(wrapper.find(".search-bar-container:not([data-busy])").exists()).toBe(true);
    });
});

describe("RemoteFilesUpload select all", () => {
    beforeEach(() => {
        setActivePinia(createPinia());
    });

    it("shows a partly selected page and toggles every file on the page", async () => {
        const wrapper = await mountInSource();
        expect(rowStates(wrapper)).toEqual([false, false]);

        await wrapper.findAll(ROW_BOX)[0]!.setValue(true);
        expect(boxState(wrapper, SELECT_ALL)).toEqual({ checked: false, indeterminate: true });

        await wrapper.findAll(ROW_BOX)[1]!.setValue(true);
        expect(boxState(wrapper, SELECT_ALL)).toEqual({ checked: true, indeterminate: false });

        await wrapper.find(SELECT_ALL).setValue(false);
        expect(rowStates(wrapper)).toEqual([false, false]);
        expect(boxState(wrapper, SELECT_ALL)).toEqual({ checked: false, indeterminate: false });

        await wrapper.find(SELECT_ALL).setValue(true);
        expect(rowStates(wrapper)).toEqual([true, true]);

        await wrapper.findAll(ROW_BOX)[0]!.setValue(false);
        expect(boxState(wrapper, SELECT_ALL)).toEqual({ checked: false, indeterminate: true });
    });
});

describe("RemoteFilesUpload details and sizes", () => {
    beforeEach(() => {
        setActivePinia(createPinia());
    });

    it("shows the description of a file source as its details", async () => {
        vi.mocked(fetchFileSources).mockResolvedValueOnce([
            { id: "source", label: "Test Source", doc: "A source", uri_root: "gxfiles://source" },
        ] as never);
        const wrapper = await mountAtRoot();

        const sourceRow = wrapper.findAll("tbody tr").filter((row) => row.text().includes("Test Source"));
        expect(sourceRow.length).toBe(1);
        expect(sourceRow[0]!.text()).toContain("A source");
    });

    it("shows no details for folders inside a file source", async () => {
        const wrapper = await mountInSource();

        const folderRow = wrapper.findAll("tbody tr").filter((row) => row.text().includes("subdir"));
        expect(folderRow.length).toBe(1);
        expect(folderRow[0]!.text()).toBe("subdir");
    });

    it("shows the size of a staged file as unknown when its file source does not report it", async () => {
        vi.mocked(browseRemoteFiles).mockResolvedValueOnce({
            entries: [
                {
                    class: "File",
                    name: "study.json",
                    uri: "gxfiles://source/study.json",
                    path: "study.json",
                    size: null,
                    ctime: "",
                },
            ],
            totalMatches: 1,
        } as never);
        const wrapper = await mountInSource();
        await wrapper.findAll(ROW_BOX)[0]!.setValue(true);

        await wrapper.find("[data-test-id='remote-files-add-selected']").trigger("click");
        await flushPromises();

        const sizeCell = wrapper.find("td.size-column");
        expect(sizeCell.exists()).toBe(true);
        expect(sizeCell.text()).toBe("Unknown");
    });
});
