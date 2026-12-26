import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import { type VariantInterface, VARIANTS } from "./variants";

import FormDataContextButtons from "./FormDataContextButtons.vue";

const localVue = getLocalVue();

function mountForCollectionTypes(collectionTypes: string[]) {
    return mount(FormDataContextButtons as object, {
        props: { collectionTypes, currentSource: "hdca", workflowTab: "", showViewCreateOptions: true },
        global: localVue,
    });
}

function createTitle(wrapper: ReturnType<typeof mountForCollectionTypes>) {
    const create = wrapper.find("[data-description='upload']");
    return create.attributes("title") ?? create.attributes("data-original-title");
}

describe("FormDataContextButtons", () => {
    it("names the collection a single builder creates", () => {
        expect(createTitle(mountForCollectionTypes(["list:paired"]))).toBe("Create a new list of pairs");
    });

    it("names a sample sheet the builder creates", () => {
        expect(createTitle(mountForCollectionTypes(["sample_sheet:paired"]))).toBe(
            "Create a new sample sheet of pairs",
        );
    });

    it("names each builder offered", () => {
        const wrapper = mountForCollectionTypes(["list:paired_or_unpaired"]);
        expect(createTitle(wrapper)).toBe("Create a new list");
        expect(wrapper.text()).toContain("List of pairs");
        expect(wrapper.text()).toContain("Mixed list of paired and unpaired");
    });

    it("keeps the close button of the open creator out of the Create button group", () => {
        const wrapper = mount(FormDataContextButtons as object, {
            props: {
                collectionTypes: ["list:paired_or_unpaired"],
                compact: true,
                currentSource: "hdca",
                workflowTab: "create",
                showViewCreateOptions: true,
            },
            global: localVue,
        });
        const close = wrapper.find<HTMLElement>("button[title='Hide Collection Creator']");
        expect(close.exists()).toBe(true);
        expect(close.element.closest("[role=group]")).toBeNull();
    });
});

describe("FormDataContextButtons groups", () => {
    const variant = VARIANTS.data as VariantInterface[];

    function mountGroups(props: Record<string, unknown> = {}) {
        return mount(FormDataContextButtons as object, {
            props: {
                collectionTypes: ["list:paired_or_unpaired"],
                currentField: 2,
                currentSource: "hdca",
                isPopulated: true,
                showFieldOptions: true,
                showViewCreateOptions: true,
                variant,
                workflowTab: "create",
                ...props,
            },
            global: localVue,
        });
    }

    it("keeps the mode toggles apart from the view and create actions", () => {
        const groups = mountGroups().findAll("[role=group]");
        const modes = groups.find((group) => group.classes("form-data-context-modes"));
        const actions = groups.find((group) => group.classes("form-data-context-actions"));
        expect(modes?.findAll("button")).toHaveLength(variant.length);
        expect(actions?.element.contains(modes?.element ?? null)).toBe(false);
        expect(actions?.find("[data-description='upload']").exists()).toBe(true);
    });

    it("tabs through the toggles, View, Create, its menu toggle and the close button in that order", () => {
        const names = mountGroups()
            .findAll("button")
            .map((button) => button.attributes("title") ?? button.text());
        expect(names).toEqual([
            "Single dataset",
            "Multiple datasets",
            "Dataset collection",
            "View currently selected",
            "Create",
            expect.stringContaining("More options for Create"),
            "Hide Collection Creator",
        ]);
    });

    it("names the close button for screen readers and closes the creator", async () => {
        const wrapper = mountGroups();
        const close = wrapper.find("button[title='Hide Collection Creator']");
        expect(close.attributes("aria-label")).toBe("Close Collection Creator");
        expect(close.element.closest("[role=group]")).toBeNull();
        await close.trigger("click");
        expect(wrapper.emitted("update:workflow-tab")).toEqual([[""]]);
    });

    it("lays the toolbar out as one row: toggles, actions, then the close button", () => {
        const root = mountGroups({ toolbar: true }).find(".form-data-context");
        expect(root.classes()).toContain("form-data-context-toolbar");
        expect(root.classes()).not.toContain("form-data-context-column");
        const children = Array.from(root.element.children);
        expect(children.map((child) => child.getAttribute("role") ?? child.tagName.toLowerCase())).toEqual([
            "group",
            "group",
            "button",
        ]);
        expect(children[0]?.classList.contains("form-data-context-modes")).toBe(true);
        expect(children[1]?.classList.contains("form-data-context-actions")).toBe(true);
        expect(children[1]?.classList.contains("g-vertical")).toBe(false);
        expect(children[2]?.getAttribute("title")).toBe("Hide Collection Creator");
    });

    it("keeps the View and Create labels in the DOM so a narrow toolbar can collapse them to the icons", () => {
        const wrapper = mountGroups({ collectionTypes: ["list"], toolbar: true, workflowTab: "" });
        const buttons = wrapper.findAll(".form-data-context-actions button");
        expect(buttons.map((button) => button.find(".form-data-context-label").text())).toEqual(["View", "Create"]);
        expect(buttons.map((button) => button.attributes("title") ?? button.attributes("data-original-title"))).toEqual(
            ["View currently selected", "Create a new list"],
        );
        expect(buttons.every((button) => button.find("svg").exists())).toBe(true);
    });

    it("keeps the Upload label in the DOM for dataset sources", () => {
        const wrapper = mountGroups({ currentSource: "hda", isPopulated: false, toolbar: true, workflowTab: "" });
        const upload = wrapper.find("[data-description='upload']");
        expect(upload.find(".form-data-context-label").text()).toBe("Upload");
        expect(upload.attributes("title") ?? upload.attributes("data-original-title")).toBe("Upload data");
    });

    it("drops the View label in the compact row but keeps its title", () => {
        const wrapper = mountGroups({ compact: true, workflowTab: "" });
        const view = wrapper.find("button[title='View currently selected']");
        expect(view.exists()).toBe(true);
        expect(view.find(".form-data-context-label").exists()).toBe(false);
    });

    it("shows no close button while the creator is closed", () => {
        expect(mountGroups({ workflowTab: "" }).find("button[title='Hide Collection Creator']").exists()).toBe(false);
    });
});
