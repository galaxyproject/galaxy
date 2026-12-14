import { compileTemplate, parse } from "@vue/compiler-sfc";
import { enableAutoUnmount, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";
import { defineComponent, nextTick } from "vue";
import { createMemoryHistory, createRouter } from "vue-router";

import glinkSource from "./GLink.vue?raw";

import GLink from "./GLink.vue";
import GTooltip from "./GTooltip.vue";

enableAutoUnmount(afterEach);

function mountInForm(linkAttrs: Record<string, unknown> = {}) {
    const onSubmit = vi.fn();
    const FormWithLink = defineComponent({
        components: { GLink },
        setup: () => ({ linkAttrs, onSubmit }),
        template: `<form @submit.prevent="onSubmit"><GLink v-bind="linkAttrs">Link</GLink></form>`,
    });
    const wrapper = mount(FormWithLink, { attachTo: document.body });
    return { wrapper, onSubmit };
}

describe("GLink", () => {
    it("does not submit the surrounding form when rendered as a button", async () => {
        const { wrapper, onSubmit } = mountInForm();

        const link = wrapper.get(".g-link");
        expect(link.element.tagName).toBe("BUTTON");
        expect(link.attributes("type")).toBe("button");

        await link.trigger("click");
        expect(onSubmit).not.toHaveBeenCalled();
    });

    it("keeps a type the caller sets", async () => {
        const { wrapper, onSubmit } = mountInForm({ type: "submit" });

        const link = wrapper.get(".g-link");
        expect(link.attributes("type")).toBe("submit");

        await link.trigger("click");
        expect(onSubmit).toHaveBeenCalledTimes(1);
    });

    it("sets no type on an anchor", () => {
        const { wrapper } = mountInForm({ href: "#target" });

        const link = wrapper.get(".g-link");
        expect(link.element.tagName).toBe("A");
        expect(link.attributes("type")).toBeUndefined();
    });
});

function makeRouter() {
    return createRouter({
        history: createMemoryHistory(),
        routes: [{ path: "/:any(.*)*", component: { template: "<div />" } }],
    });
}

// The tooltip renders inside the link, so compare only the link's own text nodes.
function ownText(element: Element) {
    return Array.from(element.childNodes)
        .filter((node) => node.nodeType === Node.TEXT_NODE)
        .map((node) => node.textContent)
        .join("");
}

describe("GLink label text", () => {
    const variants: [string, Record<string, unknown>][] = [
        ["button", {}],
        ["anchor", { href: "#target" }],
        ["router link", { to: "/somewhere" }],
    ];

    it.each(variants)("renders a %s without surrounding whitespace", (_name, props) => {
        const wrapper = mount(GLink, { props, slots: { default: "text" }, global: { plugins: [makeRouter()] } });

        expect(wrapper.element.textContent).toBe("text");
    });

    it.each(variants)("renders a %s with a tooltip without surrounding whitespace", (_name, props) => {
        const wrapper = mount(GLink, {
            props: { ...props, title: "Title", tooltip: true },
            slots: { default: "text" },
            global: { plugins: [makeRouter()] },
        });

        expect(wrapper.findComponent(GTooltip).exists()).toBe(true);
        expect(ownText(wrapper.element)).toBe("text");
    });

    it("emits no whitespace text node when compiled with preserved whitespace", () => {
        // The app build keeps whitespace between elements; the test build condenses it, so compile like the app.
        const { descriptor } = parse(glinkSource);
        const { code, errors } = compileTemplate({
            source: descriptor.template?.content ?? "",
            filename: "GLink.vue",
            id: "g-link",
            compilerOptions: { whitespace: "preserve", comments: false },
        });

        expect(errors).toEqual([]);
        expect(code).not.toContain("createTextVNode");
    });

    it("points the tooltip at the link element", async () => {
        const wrapper = mount(GLink, {
            props: { href: "#target", title: "Title", tooltip: true },
            slots: { default: "text" },
            attachTo: document.body,
        });
        await nextTick();

        const link = wrapper.get(".g-link");
        const tooltip = wrapper.getComponent(GTooltip);
        expect(tooltip.props("reference")).toBe(link.element);
        expect(link.attributes("aria-describedby")).toBe(tooltip.attributes("id"));
    });
});
