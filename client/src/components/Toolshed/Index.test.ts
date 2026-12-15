import { getLocalVue } from "@tests/vitest/helpers";
import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import Index from "./Index.vue";

const localVue = getLocalVue();

function mountIndex() {
    return mount(Index as object, {
        global: { ...localVue, stubs: { ...localVue.stubs, InstalledList: true, SearchList: true } },
    });
}

describe("Toolshed Index", () => {
    it("offers a named choice between all and installed repositories", () => {
        const wrapper = mountIndex();
        const group = wrapper.find("[role=radiogroup]");
        expect(group.attributes("aria-label")).toBe("Repositories to list");
        const radios = group.findAll<HTMLInputElement>("input[type=radio]");
        expect(radios.map((radio) => radio.element.labels?.[0]?.textContent?.trim())).toEqual([
            "Search All",
            "Installed Only",
        ]);
        expect(radios.map((radio) => radio.element.checked)).toEqual([true, false]);
        expect(wrapper.find("search-list-stub").exists()).toBe(true);
    });

    it("lists installed repositories once Installed Only is chosen", async () => {
        const wrapper = mountIndex();
        await wrapper.findAll("input[type=radio]")[1]!.setValue(true);
        expect(wrapper.find("installed-list-stub").exists()).toBe(true);
        expect(wrapper.find("search-list-stub").exists()).toBe(false);
    });

    describe("repository search", () => {
        afterEach(() => {
            vi.useRealTimers();
        });

        function searchQuery(wrapper: ReturnType<typeof mountIndex>) {
            return wrapper.findComponent({ name: "SearchList" }).props("query");
        }

        it("searches after the typing delay", async () => {
            vi.useFakeTimers();
            const wrapper = mountIndex();
            const input = wrapper.find<HTMLInputElement>("#toolshed-repo-search");
            input.element.value = "bwa";
            await input.trigger("input");
            expect(searchQuery(wrapper)).toBeFalsy();
            vi.advanceTimersByTime(1000);
            await wrapper.vm.$nextTick();
            expect(searchQuery(wrapper)).toBe("bwa");
        });

        it("searches right away when the field is committed", async () => {
            const wrapper = mountIndex();
            const input = wrapper.find<HTMLInputElement>("#toolshed-repo-search");
            await input.setValue("bwa");
            await input.trigger("change");
            expect(searchQuery(wrapper)).toBe("bwa");
        });

        it("names the clear button", () => {
            const wrapper = mountIndex();
            expect(wrapper.find("button").attributes("aria-label")).toBe("clear search (esc)");
        });

        it("shows the clear button tooltip on keyboard focus", async () => {
            const wrapper = mount(Index as object, {
                attachTo: document.body,
                global: { ...localVue, stubs: { ...localVue.stubs, InstalledList: true, SearchList: true } },
            });
            await flushPromises();
            const button = wrapper.find<HTMLButtonElement>("button");
            button.element.focus();
            await flushPromises();
            expect(wrapper.find("[role=tooltip]").attributes("data-show")).toBe("true");
            wrapper.unmount();
        });

        it("clears the search from the clear button", async () => {
            const wrapper = mountIndex();
            const input = wrapper.find<HTMLInputElement>("#toolshed-repo-search");
            await input.setValue("bwa");
            await input.trigger("change");
            await wrapper.find("button").trigger("click");
            expect(searchQuery(wrapper)).toBeFalsy();
            expect(input.element.value).toBe("");
        });

        it("clears the search with escape", async () => {
            const wrapper = mountIndex();
            const input = wrapper.find<HTMLInputElement>("#toolshed-repo-search");
            await input.setValue("bwa");
            await input.trigger("change");
            await input.trigger("keydown", { key: "Escape" });
            expect(searchQuery(wrapper)).toBeFalsy();
            expect(input.element.value).toBe("");
        });
    });
});
