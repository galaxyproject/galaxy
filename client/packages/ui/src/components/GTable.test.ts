import "@testing-library/jest-dom/vitest";

import { faCheck } from "@fortawesome/free-solid-svg-icons";
import { enableAutoUnmount, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it } from "vitest";

import GTable from "./GTable.vue";

enableAutoUnmount(afterEach);

const items = [
    { id: 1, name: "first" },
    { id: 2, name: "second" },
];

function mountSelectable(props: Record<string, unknown> = {}) {
    return mount(GTable as object, {
        props: {
            items,
            fields: [{ key: "name" }],
            selectable: true,
            clickableRows: true,
            showSelectAll: true,
            ...props,
        },
        attachTo: document.body,
    });
}

function checkbox(element: Element | undefined) {
    return element as HTMLInputElement;
}

describe("GTable selection", () => {
    it.each([undefined, "Select dataset"])("names the selection checkboxes (%s)", (title) => {
        const wrapper = mount(GTable as object, {
            props: {
                items,
                fields: [{ key: "name" }],
                selectable: true,
                showSelectAll: true,
                selectCheckboxTitle: title,
            },
            attachTo: document.body,
        });

        expect(wrapper.get("thead input").element).toHaveAccessibleName("Select all for bulk actions");
        for (const checkbox of wrapper.findAll("tbody input")) {
            expect(checkbox.element).toHaveAccessibleName(title ?? "Select for bulk actions");
        }
    });

    it("names each row's selection checkbox after its row", () => {
        const wrapper = mountSelectable({
            selectCheckboxTitle: (item: { name: string }) => `Select ${item.name}`,
        });

        const [first, second] = wrapper.findAll("tbody input");
        expect(first!.element).toHaveAccessibleName("Select first");
        expect(second!.element).toHaveAccessibleName("Select second");
    });

    // Selenium clicks the checkbox's label; the click must stop at the checkbox rather than
    // also reaching the row, whose own handler would toggle the selection a second time.
    it("selects a row once from its checkbox without counting a row click", async () => {
        const wrapper = mountSelectable();

        await wrapper.findAll("tbody tr")[0]!.get(".g-checkbox").trigger("click");

        expect(wrapper.emitted("row-select")).toEqual([[{ item: items[0], index: 0, selected: true }]]);
        expect(wrapper.emitted("row-click")).toBeUndefined();
    });

    it("selects all from the header checkbox", async () => {
        const wrapper = mountSelectable();

        await wrapper.get("thead .g-checkbox").trigger("click");

        expect(wrapper.emitted("select-all")).toEqual([[true]]);
    });

    it("shows partial selection on the header and on indeterminate rows", () => {
        const wrapper = mountSelectable({ selectedItems: [0], indeterminateItems: [1] });
        const [first, second] = wrapper.findAll("tbody input").map((row) => checkbox(row.element));
        const header = checkbox(wrapper.get("thead input").element);

        expect(header.indeterminate).toBe(true);
        expect(first!.checked).toBe(true);
        expect(first!.indeterminate).toBe(false);
        expect(second!.indeterminate).toBe(true);
    });

    it("checks the header, not partially, once every row is selected", () => {
        const wrapper = mountSelectable({ selectedItems: [0, 1] });
        const header = checkbox(wrapper.get("thead input").element);

        expect(header.checked).toBe(true);
        expect(header.indeterminate).toBe(false);
    });
});

describe("GTable sorting", () => {
    function mountSortable(slots: Record<string, string> = {}) {
        return mount(GTable as object, {
            props: {
                items,
                fields: [
                    { key: "name", label: "Name", sortable: true },
                    { key: "id", label: "Id", sortable: true },
                    { key: "note", label: "Note" },
                ],
                sortBy: "name",
            },
            slots,
            attachTo: document.body,
        });
    }

    it("exposes the sort state on sortable headers only", () => {
        const wrapper = mountSortable();
        const [name, id, note] = wrapper.findAll("thead th");

        expect(name!.attributes("aria-sort")).toBe("ascending");
        expect(name!.attributes("tabindex")).toBe("0");
        expect(id!.attributes("aria-sort")).toBe("none");
        expect(id!.attributes("tabindex")).toBe("0");
        expect(note!.attributes("aria-sort")).toBeUndefined();
        expect(note!.attributes("tabindex")).toBeUndefined();
    });

    it("sorts from the keyboard with Enter and Space", async () => {
        const wrapper = mountSortable();
        const name = wrapper.findAll("thead th")[0]!;

        await name.trigger("keydown", { key: "Enter" });
        expect(wrapper.emitted("sort-changed")).toEqual([["name", true]]);
        expect(name.attributes("aria-sort")).toBe("descending");
        expect(wrapper.findAll("tbody tr td:first-child").map((cell) => cell.text())).toEqual(["second", "first"]);

        await name.trigger("keydown", { key: " " });
        expect(wrapper.emitted("sort-changed")).toEqual([
            ["name", true],
            ["name", false],
        ]);
    });

    // Space would otherwise scroll the page as well as sorting
    it("keeps Space on a sortable header from scrolling the page", () => {
        const wrapper = mountSortable();
        const space = new KeyboardEvent("keydown", { key: " ", cancelable: true });

        wrapper.findAll("thead th")[0]!.element.dispatchEvent(space);

        expect(space.defaultPrevented).toBe(true);
    });

    it("leaves Enter alone for a control inside a header slot", async () => {
        const wrapper = mountSortable({ "head(name)": "<button class='head-control'>Options</button>" });

        await wrapper.get(".head-control").trigger("keydown", { key: "Enter" });

        expect(wrapper.emitted("sort-changed")).toBeUndefined();
    });

    it("follows sortBy and sortDesc changes from the parent", async () => {
        const wrapper = mountSortable();

        await wrapper.setProps({ sortBy: "id", sortDesc: true } as never);

        const [name, id] = wrapper.findAll("thead th");
        expect(name!.attributes("aria-sort")).toBe("none");
        expect(id!.attributes("aria-sort")).toBe("descending");
        expect(wrapper.findAll("tbody tr td:first-child").map((cell) => cell.text())).toEqual(["second", "first"]);
    });

    it("shows no sorted column once the parent clears sortBy", async () => {
        const wrapper = mountSortable();

        await wrapper.setProps({ sortBy: "" } as never);

        const [name, id] = wrapper.findAll("thead th");
        expect(name!.attributes("aria-sort")).toBe("none");
        expect(id!.attributes("aria-sort")).toBe("none");
    });

    it.each([
        ["", "none"],
        [undefined, "ascending"],
    ])("shows the update_time column as sorted only when sortBy is unset (%j)", (sortBy, ariaSort) => {
        const wrapper = mount(GTable as object, {
            props: { items, fields: [{ key: "update_time", label: "Updated", sortable: true }], sortBy },
            attachTo: document.body,
        });

        expect(wrapper.get("thead th").attributes("aria-sort")).toBe(ariaSort);
    });
});

// Browsers collapse whitespace runs, so compare text the way it renders.
function renderedText(element: Element) {
    return (element.textContent ?? "").replace(/\s+/g, " ");
}

describe("GTable header labels", () => {
    it("keeps a hidden label for assistive technology", () => {
        const wrapper = mount(GTable as object, {
            props: {
                items,
                fields: [
                    { key: "name", label: "Name" },
                    { key: "actions", label: "Actions", hideLabel: true },
                ],
            },
        });
        const [name, actions] = wrapper.findAll("th");
        expect(name!.element).toHaveAccessibleName("Name");
        expect(actions!.element).toHaveAccessibleName("Actions");
        // Styles don't load here, so the class is what tells a hidden label from a visible one.
        expect(name!.find(".g-table-sr-only").exists()).toBe(false);
        expect(actions!.find(".g-table-sr-only").exists()).toBe(true);
    });

    it("leaves a hidden label out of stacked rows too", () => {
        const wrapper = mount(GTable as object, {
            props: {
                items,
                stacked: true,
                fields: [
                    { key: "name", label: "Name" },
                    { key: "actions", label: "Actions", hideLabel: true },
                ],
            },
        });
        const [name, actions] = wrapper.findAll("tbody tr:first-child td");
        expect(name!.attributes("data-label")).toBe("Name");
        expect(actions!.attributes("data-label")).toBeUndefined();
    });
});

describe("GTable inline spacing", () => {
    it("separates a row's status icon from the cell text", () => {
        const wrapper = mount(GTable as object, {
            props: { items, fields: [{ key: "name" }], statusIcon: () => ({ icon: faCheck }) },
        });

        const cell = wrapper.get("tbody td");
        expect(cell.find("svg").exists()).toBe(true);
        expect(renderedText(cell.element)).toBe(" first");
    });

    it("separates the load-more spinner from its message", () => {
        const wrapper = mount(GTable as object, {
            props: { items, fields: [{ key: "name" }], loadMoreLoading: true, loadMoreMessage: "Loading" },
        });

        expect(renderedText(wrapper.get(".g-table-load-more").element)).toMatch(/^ Loading\.\.\./);
    });
});

describe("GTable row actions", () => {
    type Row = (typeof items)[number];

    it("decides each action's visibility, disabled state and title per row", async () => {
        const wrapper = mount(GTable as object, {
            props: {
                items,
                fields: [{ key: "name" }],
                actions: [
                    { id: "always", label: "Always", title: "Always" },
                    {
                        id: "first-only",
                        label: "First only",
                        title: "First only",
                        visible: (item: Row) => item.id === 1,
                    },
                    {
                        id: "off-for-second",
                        label: "Off",
                        title: (item: Row) => (item.id === 2 ? "Not for the second row" : "Off"),
                        disabled: (item: Row) => item.id === 2,
                    },
                ],
            },
            attachTo: document.body,
        });
        const menuOf = async (row: number) => {
            const cell = wrapper.findAll("tbody .g-table-actions-column")[row]!;
            await cell.find("button").trigger("click");
            const ids = ["always", "first-only", "off-for-second"].filter((id) => cell.find(`#${id}`).exists());
            const off = cell.find("#off-for-second");
            return {
                ids,
                disabled: off.attributes("aria-disabled") === "true" || off.attributes("disabled") !== undefined,
                title: off.attributes("title") ?? off.find("[title]").attributes("title"),
            };
        };

        expect(await menuOf(0)).toEqual({
            ids: ["always", "first-only", "off-for-second"],
            disabled: false,
            title: "Off",
        });
        expect(await menuOf(1)).toEqual({
            ids: ["always", "off-for-second"],
            disabled: true,
            title: "Not for the second row",
        });
    });

    it("separates action groups with dividers, skipping groups with nothing shown in the row", async () => {
        const menuOf = async (actions: object[]) => {
            const wrapper = mount(GTable as object, {
                props: { items: [items[0]!], fields: [{ key: "name" }], actions },
                attachTo: document.body,
            });
            const cell = wrapper.find("tbody .g-table-actions-column");
            await cell.find("button").trigger("click");
            return cell
                .findAll(".dropdown-divider, [id]")
                .map((element) => (element.classes("dropdown-divider") ? "|" : element.attributes("id")))
                .filter((id) => id === "|" || ["a", "b", "c"].includes(id!));
        };

        expect(
            await menuOf([
                { id: "a", label: "A", title: "A" },
                { id: "b", label: "B", title: "B" },
            ]),
        ).toEqual(["a", "b"]);
        expect(
            await menuOf([
                { id: "a", label: "A", title: "A", groupId: "open" },
                { id: "b", label: "B", title: "B", groupId: "stop", visible: false },
                { id: "c", label: "C", title: "C", groupId: "danger" },
            ]),
        ).toEqual(["a", "|", "c"]);
    });
});

describe("GTable row details", () => {
    it("shows details for the rows `rowDetailsShown` picks, following the item rather than its index", async () => {
        const wrapper = mount(GTable as object, {
            props: {
                items,
                fields: [{ key: "name" }],
                rowDetailsShown: (item: (typeof items)[number]) => item.id === 2,
            },
            slots: { "row-details": `<template #row-details="{ item }">details of {{ item.name }}</template>` },
        });
        const details = () => wrapper.findAll(".g-table-details-row").map((row) => row.text());

        expect(details()).toEqual(["details of second"]);
        await wrapper.setProps({ items: [...items].reverse() } as object);
        expect(details()).toEqual(["details of second"]);
        expect(wrapper.findAll("tbody tr")[1]!.classes()).toContain("g-table-details-row");
    });
});
