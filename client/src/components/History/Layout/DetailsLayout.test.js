import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { createPinia } from "pinia";
import { describe, expect, it } from "vitest";

import { useUserStore } from "@/stores/userStore";

import DetailsLayout from "./DetailsLayout.vue";

const localVue = getLocalVue();

async function createWrapper(component, localVue, userData, unwritable = false, propsData = {}) {
    const pinia = createPinia();
    const wrapper = mount(component, {
        global: localVue,
        pinia,
        props: {
            writeable: !unwritable,
            renameable: !unwritable,
            ...propsData,
        },
    });
    const userStore = useUserStore();
    userStore.currentUser = { ...userStore.currentUser, ...userData };
    return wrapper;
}

describe("DetailsLayout", () => {
    it("allows logged-in users to edit all details", async () => {
        const wrapper = await createWrapper(DetailsLayout, localVue, {
            id: "user.id",
            email: "user.email",
        });

        expect(wrapper.find(".edit-button").attributes("title")).toBe("Edit");

        // Click to edit and rename
        expect(wrapper.find(".click-to-edit-label").exists()).toBe(true);
    });

    it("prompts anonymous users to log in to edit all details, but allows rename", async () => {
        const wrapper = await createWrapper(DetailsLayout, localVue, {});

        expect(wrapper.find(".edit-button").attributes("title")).toContain("Log in");

        // Click to edit and rename should still be available
        expect(wrapper.find(".click-to-edit-label").exists()).toBe(true);
    });

    it("disallows editing and renaming if props set them to false", async () => {
        const wrapper = await createWrapper(
            DetailsLayout,
            localVue,
            {
                id: "user.id",
                email: "user.email",
            },
            true,
        );

        expect(wrapper.find(".edit-button").attributes("title")).toContain("Not Editable");
        expect(wrapper.find(".click-to-edit-label").exists()).toBe(false);
    });

    it("shows a summarized name as text", () => {
        const name = "Run <b>2</b> of the assembly";
        const wrapper = mount(DetailsLayout, {
            localVue,
            pinia: createPinia(),
            propsData: { name, summarized: "both" },
        });
        const nameDisplay = wrapper.find("[data-description='name display']");
        expect(nameDisplay.find("b").exists()).toBe(false);
        expect(nameDisplay.text()).toBe(name);
    });

    it("saves only the fields edited in the editor", async () => {
        const wrapper = await createWrapper(DetailsLayout, localVue, { id: "user.id", email: "user.email" }, false, {
            name: "history name",
            annotation: "",
            tags: [],
        });

        await wrapper.find("[data-description='editor toggle']").trigger("click");
        // A tag save that was still in flight when the editor opened lands now.
        await wrapper.setProps({ tags: ["saved_tag"] });
        await wrapper.find("[data-description='annotation input']").setValue("new annotation");
        await wrapper.find("[data-description='editor save button']").trigger("click");

        expect(wrapper.emitted("save")).toEqual([[{ annotation: "new annotation" }]]);
    });

    it("does not emit a save when nothing was edited", async () => {
        const wrapper = await createWrapper(DetailsLayout, localVue, { id: "user.id", email: "user.email" }, false, {
            name: "history name",
            annotation: "annotation",
            tags: ["tag"],
        });

        await wrapper.find("[data-description='editor toggle']").trigger("click");
        await wrapper.find("[data-description='editor save button']").trigger("click");

        expect(wrapper.emitted("save")).toBeUndefined();
    });

    it("shows a summarized annotation as text", () => {
        const annotation = 'Reads <b onclick="alert(1)">trimmed</b> with default settings';
        const wrapper = mount(DetailsLayout, {
            localVue,
            pinia: createPinia(),
            propsData: { name: "history name", annotation, summarized: "both" },
        });
        const annotationDisplay = wrapper.find("[data-description='annotation value']");
        expect(annotationDisplay.find("b").exists()).toBe(false);
        expect(annotationDisplay.text()).toBe(annotation);
    });
});
