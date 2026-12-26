import { enableAutoUnmount, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";
import { defineComponent } from "vue";
import { createMemoryHistory, createRouter } from "vue-router";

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

// Vitest condenses template whitespace, as both consumers' builds do for galaxy-ui.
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
});
