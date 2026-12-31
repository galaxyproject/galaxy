import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import CollectionTree from "./CollectionTree.vue";

describe("CollectionTree", () => {
    it("shows element info as text and renders a sanitized peek", () => {
        const markup = '<img src="x" onerror="alert(1)"><i>info</i>';
        const peek =
            '<table><tr><td onclick="alert(1)" style="position: fixed">row</td></tr></table><script>alert(1)</script>';
        const wrapper = mount(CollectionTree, {
            localVue: getLocalVue(),
            propsData: {
                node: {
                    name: "list",
                    elements: [{ id: "e1", element_identifier: "a", object: { misc_info: markup, peek } }],
                },
            },
        });

        const child = wrapper.findAllComponents(CollectionTree).at(1);
        const [info, peekBlock] = child.findAll("pre code").wrappers;
        expect(info.text()).toBe(markup);
        expect(info.element.children.length).toBe(0);
        expect(peekBlock.find("td").text()).toBe("row");
        expect(peekBlock.find("td").attributes("onclick")).toBeUndefined();
        expect(peekBlock.find("td").attributes("style")).toBeUndefined();
        expect(peekBlock.find("script").exists()).toBe(false);
    });

    it("drops an image from a peek", () => {
        const peek = '<table><tr><td><img src="x">row</td></tr></table>';
        const wrapper = mount(CollectionTree, {
            localVue: getLocalVue(),
            propsData: { node: { name: "list", elements: [{ id: "e1", element_identifier: "a", object: { peek } }] } },
        });

        const peekBlock = wrapper.findAllComponents(CollectionTree).at(1).find("pre code");
        expect(peekBlock.find("td").text()).toBe("row");
        expect(peekBlock.find("img").exists()).toBe(false);
    });
});
