import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { getCitations } from "@/components/Citation/services";

import ToolFooter from "./ToolFooter.vue";

const localVue = getLocalVue(true);

const citationsA = [
    {
        raw: "@misc{entry_a, year = {1111}}",
        cite: {
            format: vi.fn(
                () =>
                    '<div class="csl-bib-body"><div data-csl-entry-id="entry_a" class="csl-entry">Entry A (1111)</div></div>',
            ),
            data: [{ URL: "https://example.com/a" }],
        },
    },
];

const citationsB = [
    {
        raw: "@misc{entry_b, year = {2222}}",
        cite: {
            format: vi.fn(
                () =>
                    '<div class="csl-bib-body"><div data-csl-entry-id="entry_b" class="csl-entry">Entry B (2222)</div></div>',
            ),
            data: [{ URL: "https://example.com/b" }],
        },
    },
];

vi.mock("@/components/Citation/services", () => ({
    getCitations: vi.fn((source, id) => {
        if (id === "tool_a") {
            return Promise.resolve({ citations: citationsA, warnings: [] });
        } else if (id === "tool_b") {
            return Promise.resolve({ citations: citationsB, warnings: [] });
        }
        return Promise.resolve({ citations: [], warnings: [] });
    }),
}));

describe("ToolFooter", () => {
    let wrapper;

    beforeEach(() => {
        wrapper = mount(ToolFooter, {
            props: {
                id: "tool_a",
                hasCitations: true,
                xrefs: [],
                license: "tool_license",
                creators: [],
                requirements: [],
            },
            global: localVue,
            stubs: {
                CitationItem: false,
                License: true,
                Creators: true,
                FontAwesomeIcon: true,
                Heading: true,
            },
        });
    });

    it("check props", async () => {
        await flushPromises();
        const referenceA = wrapper.find(".formatted-reference .csl-entry");
        expect(referenceA.attributes()["data-csl-entry-id"]).toBe("entry_a");
        expect(referenceA.text()).toContain("1111");
        await wrapper.setProps({ id: "tool_b" });
        await flushPromises();
        const referenceB = wrapper.find(".formatted-reference .csl-entry");
        expect(referenceB.attributes()["data-csl-entry-id"]).toBe("entry_b");
        expect(referenceB.text()).toContain("2222");
    });

    it("loads the citations of a user-defined tool by its uuid", async () => {
        await wrapper.setProps({ id: "user_tool", toolUuid: "user-tool-uuid" });
        expect(getCitations).toHaveBeenLastCalledWith("tools", "user_tool", "user-tool-uuid");
    });
});
