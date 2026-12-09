import "tests/jest/mockHelpPopovers";

import { createTestingPinia } from "@pinia/testing";
import { getLocalVue } from "@tests/jest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { setupMockConfig } from "tests/jest/mockConfig";

import { getSelectableObjectStores } from "@/api/objectStores";
import { ROOT_COMPONENT } from "@/utils/navigation/schema";

import SelectObjectStore from "./SelectObjectStore.vue";

jest.mock("@/api/objectStores");

function userObjectStore(uuid: string, hidden: boolean, purged: boolean) {
    return {
        object_store_id: `user_objects://${uuid}`,
        uuid,
        name: uuid,
        badges: [],
        quota: { enabled: false },
        private: false,
        hidden,
        purged,
        active: !purged,
        secrets: [],
        template_id: "disk",
        template_version: 0,
        type: "disk",
        variables: null,
    };
}

const OBJECT_STORES = [
    { object_store_id: "object_store_1", badges: [], quota: { enabled: false }, private: false, name: "Store 1" },
    userObjectStore("visible", false, false),
    userObjectStore("hidden", true, false),
    userObjectStore("purged", false, true),
];

const SELECTION = ROOT_COMPONENT.preferences.object_store_selection;

setupMockConfig({});

describe("SelectObjectStore.vue", () => {
    it("offers neither hidden nor purged user object stores", async () => {
        createTestingPinia();
        const mockGetObjectStores = getSelectableObjectStores as jest.MockedFunction<typeof getSelectableObjectStores>;
        mockGetObjectStores.mockResolvedValue(OBJECT_STORES as Awaited<ReturnType<typeof getSelectableObjectStores>>);

        const wrapper = mount(SelectObjectStore as object, {
            propsData: { defaultOptionTitle: "Default", defaultOptionDescription: "Default", forWhat: "outputs" },
            localVue: getLocalVue(true),
        });
        await flushPromises();

        const offered = wrapper
            .findAll(SELECTION.option_cards.selector)
            .wrappers.map((el) => el.attributes("data-source-option-card-id"));
        expect(offered).toEqual(["__null__", "object_store_1", "user_objects://visible"]);
    });
});
