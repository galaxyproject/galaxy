import { createTestRouter, getLocalVue, withPlugins } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";

import FromFile from "./FromFile.vue";
import FromUrl from "./FromUrl.vue";

let lastPostRequest: Map<string, string>;

vi.mock("axios", () => ({
    default: {
        post: vi.fn((_url, request) => {
            lastPostRequest = request;
        }),
        isAxiosError: vi.fn(() => true),
    },
}));

const localVue = getLocalVue(true);

const sharedUrl = "http://127.0.0.1:8081/u/admin/w/unnamed-workflow";
const sharedUrlTrailingSlash = "http://127.0.0.1:8081/u/admin/w/unnamed-workflow/";
const sharedUrlJson = "http://127.0.0.1:8081/u/admin/w/unnamed-workflow/json";
const invalidUrl = "http://127.0.0.1:8081/u/admin/w/unnamed-workflow/additional-stuff/";

describe("FromUrl", () => {
    it("converts shared urls to json urls", async () => {
        const router = createTestRouter();
        const wrapper = mount(FromUrl as object, { localVue, router });

        {
            const input = wrapper.find("#workflow-import-url-input");
            await input.setValue(sharedUrl);

            const form = wrapper.find("form");
            await form.trigger("submit");

            expect(lastPostRequest.get("archive_source")).toEqual(sharedUrlJson);
        }

        {
            const input = wrapper.find("#workflow-import-url-input");
            await input.setValue(sharedUrlTrailingSlash);

            const form = wrapper.find("form");
            await form.trigger("submit");

            expect(lastPostRequest.get("archive_source")).toEqual(sharedUrlJson);
        }

        {
            const input = wrapper.find("#workflow-import-url-input");
            await input.setValue(sharedUrlJson);

            const form = wrapper.find("form");
            await form.trigger("submit");

            expect(lastPostRequest.get("archive_source")).toEqual(sharedUrlJson);
        }

        {
            const input = wrapper.find("#workflow-import-url-input");
            await input.setValue(invalidUrl);

            const form = wrapper.find("form");
            await form.trigger("submit");

            expect(lastPostRequest.get("archive_source")).toEqual(invalidUrl);
        }
    });
});

describe("FromUrl input", () => {
    it("renders a URL GFormInput and reports whether it holds a value", async () => {
        const wrapper = mount(FromUrl as object, { global: withPlugins(localVue, createTestRouter()) });
        const input = wrapper.find("#workflow-import-url-input");
        expect(input.classes()).toContain("g-form-input");
        expect(input.attributes("type")).toBe("url");
        expect(input.attributes("aria-label")).toBe("Workflow Import URL");

        await input.setValue(sharedUrl);
        await input.setValue("");

        expect(wrapper.emitted("input-valid")).toEqual([[true], [false]]);
    });
});

describe("FromFile", () => {
    it("can mount the component", async () => {
        const router = createTestRouter();
        const wrapper = mount(FromFile as object, { localVue, router });
        expect(wrapper.find("form").exists()).toBe(true);
    });
});
