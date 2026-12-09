import "@tests/vitest/mockHelpPopovers";

import { getFakeRegisteredUser } from "@tests/test-data";
import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { describe, expect, it } from "vitest";

import { useServerMock } from "@/api/client/__mocks__";
import { setupSelectableMock } from "@/components/ObjectStore/mockServices";
import { useUserStore } from "@/stores/userStore";
import { ROOT_COMPONENT } from "@/utils/navigation/schema";

import UserPreferredObjectStore from "./UserPreferredObjectStore.vue";
import GModal from "@/components/BaseComponents/GModal.vue";

setupSelectableMock();

const localVue = getLocalVue(true);

const { server, http } = useServerMock();

async function mountComponent() {
    server.use(
        http.get("/api/configuration", ({ response }) => {
            return response(200).json({});
        }),
    );

    const wrapper = mount(UserPreferredObjectStore as object, {
        localVue,
    });

    await flushPromises();

    return wrapper;
}

describe("UserPreferredObjectStore.vue", () => {
    it("updates object store to default on selection null", async () => {
        const wrapper = await mountComponent();

        const els = wrapper.findAll(ROOT_COMPONENT.preferences.object_store_selection.option_cards.selector);
        expect(els.length).toBe(3);

        const galaxyDefaultOption = wrapper.find(
            ROOT_COMPONENT.preferences.object_store_selection.option_card({ object_store_id: "__null__" }).selector,
        );

        expect(galaxyDefaultOption.exists()).toBeTruthy();

        server.use(
            http.put("/api/users/{user_id}", ({ response }) => {
                return response(200).json(getFakeRegisteredUser({ preferred_object_store_id: null }));
            }),
        );

        await galaxyDefaultOption.trigger("click");
        await flushPromises();

        const errorEl = wrapper.find(".object-store-selection-error");
        expect(errorEl.exists()).toBeFalsy();
    });

    it("updates object store to default on actual selection", async () => {
        const wrapper = await mountComponent();

        const objectStore2Option = wrapper.find(
            ROOT_COMPONENT.preferences.object_store_selection.option_card({ object_store_id: "object_store_2" })
                .selector,
        );

        expect(objectStore2Option.exists()).toBeTruthy();

        server.use(
            http.put("/api/users/{user_id}", ({ response }) => {
                return response(200).json(getFakeRegisteredUser({ preferred_object_store_id: "object_store_2" }));
            }),
        );

        await objectStore2Option.trigger("click");
        await flushPromises();

        const errorEl = wrapper.find(".object-store-selection-error");
        expect(errorEl.exists()).toBeFalsy();
    });

    it("displayed error if user update fails", async () => {
        const wrapper = await mountComponent();

        const galaxyDefaultOption = wrapper.find(
            ROOT_COMPONENT.preferences.object_store_selection.option_card({ object_store_id: "__null__" }).selector,
        );
        const objectStoreOptionOption = wrapper.find(
            ROOT_COMPONENT.preferences.object_store_selection.option_card({ object_store_id: "object_store_1" })
                .selector,
        );

        expect(galaxyDefaultOption.exists()).toBeTruthy();

        expect(objectStoreOptionOption.exists()).toBeTruthy();

        server.use(
            http.put("/api/users/{user_id}", ({ response }) => {
                return response("4XX").json({ err_msg: "problem with selection..", err_code: 400 }, { status: 400 });
            }),
        );

        const objectStoreOptionButton = wrapper.find(
            ROOT_COMPONENT.preferences.object_store_selection.option_card_select({ object_store_id: "object_store_1" })
                .selector,
        );

        await objectStoreOptionButton.trigger("click");

        await galaxyDefaultOption.trigger("click");
        await flushPromises();

        const errorEl = wrapper.find(".object-store-selection-error");
        expect(errorEl.exists()).toBeTruthy();
        expect(errorEl.text()).toContain("problem with selection..");
    });

    it("emits reset when the modal is closed", async () => {
        const wrapper = await mountComponent();

        wrapper.findComponent(GModal).vm.$emit("close");
        await flushPromises();

        expect(wrapper.emitted("reset")).toHaveLength(1);
    });

    it("updates the user store with the new selection", async () => {
        const userStore = useUserStore();
        userStore.currentUser = getFakeRegisteredUser({ preferred_object_store_id: null });

        const wrapper = await mountComponent();

        server.use(
            http.put("/api/users/{user_id}", ({ response }) => {
                return response(200).json(getFakeRegisteredUser({ preferred_object_store_id: "object_store_2" }));
            }),
        );

        await wrapper
            .find(
                ROOT_COMPONENT.preferences.object_store_selection.option_card_select({
                    object_store_id: "object_store_2",
                }).selector,
            )
            .trigger("click");
        await flushPromises();

        expect(userStore.setCurrentUser).toHaveBeenCalledWith(
            expect.objectContaining({ preferred_object_store_id: "object_store_2" }),
        );
    });
});
