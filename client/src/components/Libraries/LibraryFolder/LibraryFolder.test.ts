import { createTestRouter, getLocalVue, withPlugins } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { beforeEach, describe, expect, it, vi } from "vitest";

import LibraryFolder from "./LibraryFolder.vue";

const LONG_MESSAGE = "Paired reads from the second sequencing run of the pilot";

const { totalRows } = vi.hoisted(() => ({ totalRows: { value: 1 } }));

vi.mock("./services", () => ({
    Services: class {
        getFolderContents() {
            return Promise.resolve({
                folder_contents: [
                    { id: "dataset_id", type: "file", name: "reads.fastq", deleted: false, message: LONG_MESSAGE },
                ],
                metadata: { can_add_library_item: true, total_rows: totalRows.value, full_path: [] },
            });
        }
    },
}));

const localVue = getLocalVue();
const routes = [
    { path: "/libraries/folders/:folder_id", name: "LibraryFolder", component: {} },
    { path: "/libraries/folders/:folder_id/dataset/:dataset_id", name: "LibraryDataset", component: {} },
];

async function mountLibraryFolder(router = createTestRouter(routes), page?: number) {
    const wrapper = mount(LibraryFolder as object, {
        props: { folder_id: "folder_id", page },
        global: {
            ...withPlugins(localVue, router),
            stubs: { ...localVue.stubs, FolderTopBar: true },
        },
    });
    await flushPromises();
    return wrapper;
}

function rowCheckboxNames(wrapper: ReturnType<typeof mount>) {
    return wrapper.findAll("tbody input[type='checkbox']").map((box) => box.attributes("aria-label"));
}

describe("LibraryFolder", () => {
    beforeEach(() => {
        totalRows.value = 1;
    });

    it("names each row's selection checkbox after the row", async () => {
        const wrapper = await mountLibraryFolder();

        expect(rowCheckboxNames(wrapper)).toEqual(["Select reads.fastq"]);
    });

    it("gives a new, still unnamed folder row a generic selection checkbox name", async () => {
        const wrapper = await mountLibraryFolder();

        (wrapper.vm as unknown as { newFolder: () => void }).newFolder();
        await flushPromises();

        expect(rowCheckboxNames(wrapper)).toEqual(["Select for bulk actions", "Select reads.fastq"]);
    });

    it("expands a long message without selecting its row", async () => {
        const wrapper = await mountLibraryFolder();
        expect(wrapper.text()).not.toContain(LONG_MESSAGE);

        await wrapper.get("tbody button.more-text-btn").trigger("click");

        expect(wrapper.text()).toContain(LONG_MESSAGE);
        expect(wrapper.get<HTMLInputElement>("tbody input[type='checkbox']").element.checked).toBe(false);
    });

    it("links each dataset row to its dataset route", async () => {
        const wrapper = await mountLibraryFolder();

        expect(wrapper.find("tbody a").attributes("href")).toBe("/libraries/folders/folder_id/dataset/dataset_id");
    });

    it("names the per-page input after its visible text", async () => {
        const wrapper = await mountLibraryFolder();
        const input = wrapper.find("input#paginationPerPage");
        const label = wrapper.find(`#${input.attributes("aria-labelledby")}`);

        expect(label.text()).toBe("per page, 1 total");
    });

    it("routes to the clicked page of the folder", async () => {
        totalRows.value = 25;
        const router = createTestRouter(routes);
        const push = vi.spyOn(router, "push").mockResolvedValue(undefined);
        const wrapper = await mountLibraryFolder(router);

        await wrapper.find("nav[aria-label='Pagination'] button[data-page='2']").trigger("click");

        expect(push).toHaveBeenCalledWith({ name: "LibraryFolder", params: { folder_id: "folder_id", page: 2 } });
    });

    it("moves to the last page when the current page is past the end", async () => {
        totalRows.value = 25;
        const router = createTestRouter(routes);
        const push = vi.spyOn(router, "push").mockResolvedValue(undefined);

        await mountLibraryFolder(router, 5);

        expect(push).toHaveBeenCalledWith({ name: "LibraryFolder", params: { folder_id: "folder_id", page: 3 } });
    });

    it("stays on a page that exists", async () => {
        totalRows.value = 25;
        const router = createTestRouter(routes);
        const push = vi.spyOn(router, "push").mockResolvedValue(undefined);

        await mountLibraryFolder(router, 3);

        expect(push).not.toHaveBeenCalled();
    });
});
