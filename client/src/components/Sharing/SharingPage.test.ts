import { getLocalVue } from "@tests/jest/helpers";
import { mount } from "@vue/test-utils";
import axios from "axios";
import flushPromises from "flush-promises";
import { createPinia } from "pinia";
import { ref } from "vue";

import SharingPage from "./SharingPage.vue";

jest.mock("axios");
jest.mock("@/app", () => ({
    getGalaxyInstance: () => ({ user: { get: () => "username" } }),
}));
jest.mock("@/composables/config", () => ({
    useConfig: () => ({ config: ref({}), isConfigLoaded: ref(true) }),
}));

const ACCESSIBLE = ".make-accessible input";
const PUBLISHED = ".make-publishable input";

const mockedAxios = axios as jest.Mocked<typeof axios>;

function sharingStatus(importable: boolean, published: boolean) {
    return {
        id: "history_id",
        title: "My History",
        username_and_slug: "username/h/my-history",
        importable,
        published,
        users_shared_with: [],
        extra: { can_change: [], cannot_change: [] },
        errors: [],
    };
}

async function mountSharingPage() {
    mockedAxios.get.mockResolvedValue({ data: sharingStatus(false, false) });
    const wrapper = mount(SharingPage as object, {
        propsData: { id: "history_id", pluralName: "histories", modelClass: "History" },
        localVue: getLocalVue(true),
        pinia: createPinia(),
    });
    await flushPromises();
    return wrapper;
}

describe("SharingPage.vue", () => {
    it("keeps the history published when the response about link access arrives late", async () => {
        const respond: Record<string, (response: { data: object }) => void> = {};
        mockedAxios.put.mockImplementation(
            (url) => new Promise((resolve) => (respond[url.split("/").pop() as string] = resolve)),
        );
        const wrapper = await mountSharingPage();
        const isChecked = (selector: string) => (wrapper.find(selector).element as HTMLInputElement).checked;

        await wrapper.find(ACCESSIBLE).setChecked(true);
        await wrapper.find(PUBLISHED).setChecked(true);
        expect(Object.keys(respond)).toEqual(["enable_link_access", "publish"]);

        respond["publish"]?.({ data: sharingStatus(true, true) });
        await flushPromises();
        respond["enable_link_access"]?.({ data: sharingStatus(true, false) });
        await flushPromises();

        expect(isChecked(ACCESSIBLE)).toBe(true);
        expect(isChecked(PUBLISHED)).toBe(true);
    });
});
