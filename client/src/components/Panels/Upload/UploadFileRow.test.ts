import { createTestingPinia } from "@pinia/testing";
import { getFakeHistorySummary } from "@tests/test-data";
import { getLocalVue, withPlugins } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";

import { useServerMock } from "@/api/client/__mocks__";
import { makeUrlItem, withUploadState } from "@/composables/upload/testHelpers/uploadFixtures";
import type { NewUploadItem } from "@/composables/upload/uploadItemTypes";
import { seedCurrentHistory } from "@/stores/testUtils";

import UploadFileRow from "./UploadFileRow.vue";
import CopyToClipboard from "@/components/CopyToClipboard.vue";

const localVue = getLocalVue();
const { server, http } = useServerMock();

server.use(http.get("/api/configuration", ({ response }) => response(200).json({})));

function mountRow(item: NewUploadItem) {
    const pinia = createTestingPinia({ createSpy: vi.fn, stubActions: false });
    seedCurrentHistory(getFakeHistorySummary({ id: "hist-a", name: "History A" }), pinia);

    return mount(UploadFileRow, {
        props: { file: withUploadState(item) },
        global: {
            ...withPlugins(localVue, pinia),
            stubs: {
                ...localVue.stubs,
                CopyToClipboard: true,
                FontAwesomeIcon: true,
                SwitchToHistoryLink: true,
                UtcDate: true,
            },
        },
    });
}

describe("UploadFileRow", () => {
    it("names its progress bar after the file", () => {
        const wrapper = mountRow(makeUrlItem({ name: "reads.fastq" }));

        expect(wrapper.get("[role='progressbar']").attributes("aria-label")).toBe("Upload progress of reads.fastq");
    });

    it("can be clicked only when it has parts to show", async () => {
        const clickTarget = ".g-card-click-target";
        expect(mountRow(makeUrlItem()).find(clickTarget).exists()).toBe(false);

        const composite = {
            ...makeUrlItem({ name: "velvet" }),
            uploadMode: "composite-file",
            slots: [{ slotName: "Sequences", src: "url", displayName: "sequences.txt" }],
        } as never;
        const wrapper = mountRow(composite);
        expect(wrapper.find(".slot-list").exists()).toBe(false);
        await wrapper.get(clickTarget).trigger("click");
        expect(wrapper.get(".slot-list").text()).toContain("sequences.txt");
    });
});

describe("UploadFileRow source URL", () => {
    it("renders the source URL from the item display info", () => {
        const wrapper = mountRow(makeUrlItem());

        const url = wrapper.find(".source-url-text");
        expect(url.exists()).toBe(true);
        expect(url.text()).toContain("http://example.com/file.txt");
        expect(url.attributes("title")).toBe("http://example.com/file.txt");

        const copyIcon = wrapper.findComponent(CopyToClipboard);
        expect(copyIcon.exists()).toBe(true);
        expect(copyIcon.props("text")).toBe("http://example.com/file.txt");
    });
});
