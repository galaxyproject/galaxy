import { getLocalVue, withPlugins } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import { defineComponent, h, nextTick, ref } from "vue";
import { createMemoryHistory, createRouter } from "vue-router";

import GButton from "./GButton.vue";

const localVue = getLocalVue(true);

function mountGButton(props: object) {
    return mount(GButton as object, { propsData: props, localVue });
}

describe("GButton.vue", () => {
    it("uses the regular title when enabled", () => {
        const wrapper = mountGButton({ title: "Click me" });
        const button = wrapper.get("button");

        expect(button.attributes("title")).toBe("Click me");
        expect(button.attributes("data-title")).toBe("Click me");
    });

    it("uses the disabled title when disabled", () => {
        const wrapper = mountGButton({
            disabled: true,
            title: "Click me",
            disabledTitle: "Cannot click right now",
        });
        const button = wrapper.get("button");

        expect(button.attributes("title")).toBe("Cannot click right now");
        expect(button.attributes("data-title")).toBe("Cannot click right now");
    });

    it("falls back to the regular title when disabled without a disabled title", () => {
        const wrapper = mountGButton({ disabled: true, title: "Click me" });
        const button = wrapper.get("button");

        expect(button.attributes("title")).toBe("Click me");
    });

    // A disabled button must stay hoverable so the (disabled) title can surface its
    // tooltip. We mark it disabled via aria-disabled and a JS click guard rather than
    // the native `disabled` attribute (which would suppress hover events).
    it("remains hoverable when disabled", () => {
        const wrapper = mountGButton({ disabled: true, disabledTitle: "Nope" });
        const button = wrapper.get("button");

        expect(button.attributes("aria-disabled")).toBe("true");
        expect(button.attributes("disabled")).toBeUndefined();
    });

    it("does not emit click when disabled", async () => {
        const wrapper = mountGButton({ disabled: true, disabledTitle: "Nope" });

        await wrapper.get("button").trigger("click");

        expect(wrapper.emitted("click")).toBeUndefined();
    });

    it("emits click when enabled", async () => {
        const wrapper = mountGButton({ title: "Click me" });

        await wrapper.get("button").trigger("click");

        expect(wrapper.emitted("click")).toHaveLength(1);
    });

    it("passes listeners it does not emit, like blur, to the button", async () => {
        const onBlur = vi.fn();
        const wrapper = mount(defineComponent({ render: () => h(GButton, { onBlur }, () => "Copy") }), {
            global: localVue,
        });

        await wrapper.get("button").trigger("blur");

        expect(onBlur).toHaveBeenCalledTimes(1);
    });
});

describe("GButton.vue loading", () => {
    it("shows a spinner and marks itself busy while loading", () => {
        const wrapper = mountGButton({ loading: true });
        const button = wrapper.get("button");

        expect(button.attributes("aria-busy")).toBe("true");
        expect(button.find('[data-icon="spinner"]').exists()).toBe(true);
    });

    // An inline button is not a flex container, so the spinner needs a space to keep it off the label.
    it("keeps a space between the spinner and the label", () => {
        const wrapper = mount(GButton as object, {
            propsData: { inline: true, loading: true },
            slots: { default: "Save" },
            localVue,
        });

        expect(wrapper.get("button").element.textContent).toBe(" Save");
    });

    it("ignores clicks while loading", async () => {
        const wrapper = mountGButton({ loading: true });

        await wrapper.get("button").trigger("click");

        expect(wrapper.emitted("click")).toBeUndefined();
    });

    it("renders a loading router-link button as a plain button so it cannot navigate", () => {
        const wrapper = mount(GButton as object, {
            propsData: { to: "/pages/create", loading: true },
            localVue,
            router: routerWithRoutes(),
        });

        expect(wrapper.element.tagName).toBe("BUTTON");
    });

    it("drops the spinner and busy state and takes clicks again once loading ends", async () => {
        const wrapper = mountGButton({ loading: true });
        await wrapper.setProps({ loading: false } as object);
        const button = wrapper.get("button");

        expect(button.attributes("aria-busy")).toBeUndefined();
        expect(button.find('[data-icon="spinner"]').exists()).toBe(false);

        await button.trigger("click");
        expect(wrapper.emitted("click")).toHaveLength(1);
    });

    // Loading is a wait, not an unavailable action, so the button keeps its colour.
    it("does not look or announce itself as disabled while loading", () => {
        const button = mountGButton({ loading: true }).get("button");

        expect(button.classes()).not.toContain("g-disabled");
        expect(button.attributes("aria-disabled")).toBeUndefined();
    });
});

describe("GButton.vue click propagation", () => {
    // A native disabled button dispatches no click at all, so nothing reaches clickable
    // ancestors. GButton renders `aria-disabled` instead of the native attribute, so the
    // guard in `onClick` has to stop the event itself.
    function mountInClickableParent(props: object) {
        const onParentClick = vi.fn();

        const wrapper = mount(
            {
                components: { GButton },
                props: ["buttonProps"],
                template: `<div @click="onParentClick"><GButton v-bind="buttonProps">Click me</GButton></div>`,
                methods: { onParentClick },
            } as object,
            { propsData: { buttonProps: props }, localVue },
        );

        return { wrapper, onParentClick, button: wrapper.getComponent(GButton as object) };
    }

    it("does not bubble a click to clickable ancestors when disabled", async () => {
        const { onParentClick, button } = mountInClickableParent({ disabled: true, disabledTitle: "Nope" });

        await button.get("button").trigger("click");

        expect(button.emitted("click")).toBeUndefined();
        expect(onParentClick).not.toHaveBeenCalled();
    });

    it("bubbles a click to clickable ancestors when enabled", async () => {
        const { onParentClick, button } = mountInClickableParent({});

        await button.get("button").trigger("click");

        expect(button.emitted("click")).toHaveLength(1);
        expect(onParentClick).toHaveBeenCalledTimes(1);
    });
});

const RouteStub = { render: () => null };

function routerWithRoutes(paths = ["/", "/pages/create"], base?: string) {
    return createRouter({
        history: createMemoryHistory(base),
        routes: paths.map((path) => ({ path, component: RouteStub })),
    });
}

describe("GButton.vue router-link root", () => {
    // A styled tooltip replaces the native title. RouterLink runs in Vue 3 mode, where a
    // `false` attribute renders as the string "false" instead of being dropped.
    it("leaves the native title off a router link with a tooltip", () => {
        const wrapper = mount(GButton as object, {
            propsData: { to: "/pages/create", title: "Create a page", tooltip: true },
            localVue,
            router: routerWithRoutes(),
        });

        expect(wrapper.get("a").attributes("title")).toBeUndefined();
    });

    // The click listener reaches the RouterLink's rendered anchor by fallthrough, alongside
    // RouterLink's own navigation handler.
    it("emits click exactly once from a router-link root", async () => {
        const router = routerWithRoutes();
        const wrapper = mount(GButton as object, {
            propsData: { to: "/pages/create" },
            localVue,
            router,
        });

        await wrapper.trigger("click");

        expect(wrapper.emitted("click")).toHaveLength(1);
    });

    // The plain roots bind the same single listener directly.
    it("emits click exactly once from a plain button root", async () => {
        const wrapper = mountGButton({});

        await wrapper.get("button").trigger("click");

        expect(wrapper.emitted("click")).toHaveLength(1);
    });

    it("emits click exactly once from a plain anchor root", async () => {
        const wrapper = mountGButton({ href: "https://example.org" });

        await wrapper.get("a").trigger("click");

        expect(wrapper.emitted("click")).toHaveLength(1);
    });
});

describe("GButton.vue disabled navigation", () => {
    // A disabled button with a `to` prop must not navigate: an empty `to` is not a
    // reliable no-op in vue-router, so a disabled GButton renders as a plain button
    // instead and has no navigation behaviour to suppress.
    it("renders an enabled router-link button as an anchor", () => {
        const router = routerWithRoutes();
        const wrapper = mount(GButton as object, {
            propsData: { to: "/pages/create" },
            localVue,
            router,
        });

        expect(wrapper.element.tagName).toBe("A");
    });

    it("renders a disabled router-link button as a plain button", () => {
        const router = routerWithRoutes();
        const wrapper = mount(GButton as object, {
            propsData: { to: "/pages/create", disabled: true, disabledTitle: "Nope" },
            localVue,
            router,
        });

        expect(wrapper.element.tagName).toBe("BUTTON");
    });

    it("does not navigate when a disabled router-link button is clicked", async () => {
        const router = routerWithRoutes(["/start", "/pages/create"]);
        await router.push("/start?keep=me");
        const routeBeforeClick = router.currentRoute.value.fullPath;
        const wrapper = mount(GButton as object, {
            propsData: { to: "/pages/create", disabled: true },
            localVue,
            router,
        });

        await wrapper.trigger("click");

        expect(router.currentRoute.value.fullPath).toBe(routeBeforeClick);
    });
});

describe("GButton.vue link targets", () => {
    // Galaxy can be served under a URL prefix, so a router link's href has to come from
    // the router, which knows the base -- open-in-new-tab and copy-link use it as is.
    it("renders a router link's href with the router base", () => {
        const router = routerWithRoutes(["/", "/pages/create"], "/galaxypf/");
        const wrapper = mount(GButton as object, {
            propsData: { to: "/pages/create" },
            localVue,
            router,
        });

        expect(wrapper.get("a").attributes("href")).toBe("/galaxypf/pages/create");
    });

    it("renders a plain anchor's href as given", () => {
        const wrapper = mountGButton({ href: "https://example.org/data.txt" });

        expect(wrapper.get("a").attributes("href")).toBe("https://example.org/data.txt");
    });

    it("renders no href when disabled", () => {
        const wrapper = mountGButton({ href: "https://example.org/data.txt", disabled: true });

        expect(wrapper.get("button").attributes("href")).toBeUndefined();
    });
});

describe("GButton.vue pressed", () => {
    it("announces itself as a toggle that is pressed", () => {
        const wrapper = mountGButton({ pressed: true });

        expect(wrapper.get("button").attributes("aria-pressed")).toBe("true");
    });

    it("announces itself as a toggle that is not pressed", () => {
        const wrapper = mountGButton({ pressed: false });

        expect(wrapper.get("button").attributes("aria-pressed")).toBe("false");
    });

    it("is not announced as a toggle when pressed is not passed", () => {
        const wrapper = mountGButton({});

        expect(wrapper.get("button").attributes("aria-pressed")).toBeUndefined();
    });

    it("lets an explicit aria-pressed from the consumer win", () => {
        const wrapper = mountGButton({ pressed: true, "aria-pressed": "mixed" });

        expect(wrapper.get("button").attributes("aria-pressed")).toBe("mixed");
    });

    // aria-pressed is not allowed on links.
    it("leaves aria-pressed off a router-link root", () => {
        const wrapper = mount(GButton as object, {
            propsData: { to: "/pages/create", pressed: true },
            localVue,
            router: routerWithRoutes(),
        });

        expect(wrapper.get("a").attributes("aria-pressed")).toBeUndefined();
    });

    // A disclosure button announces its state through aria-expanded; aria-pressed would contradict it.
    it.each([
        ["aria-expanded", "true"],
        ["aria-haspopup", "true"],
    ])("leaves aria-pressed off when %s is passed", (attribute, value) => {
        const wrapper = mountGButton({ pressed: true, [attribute]: value });
        const button = wrapper.get("button");

        expect(button.attributes("aria-pressed")).toBeUndefined();
        expect(button.attributes(attribute)).toBe(value);
        expect(button.classes()).toContain("g-pressed");
    });

    it("drops aria-pressed once aria-expanded is passed later", async () => {
        const expanded = ref<string>();
        const Parent = defineComponent({
            render: () => h(GButton as object, { pressed: true, "aria-expanded": expanded.value }),
        });
        const wrapper = mount(Parent, { global: withPlugins(localVue) });
        expect(wrapper.get("button").attributes("aria-pressed")).toBe("true");

        expanded.value = "false";
        await nextTick();

        expect(wrapper.get("button").attributes("aria-pressed")).toBeUndefined();
    });

    it("emits the toggled state on click", async () => {
        const wrapper = mountGButton({ pressed: false });

        await wrapper.get("button").trigger("click");

        expect(wrapper.emitted("update:pressed")).toEqual([[true]]);
    });
});

describe("GButton.vue attributes", () => {
    it("puts a consumer's class and style on the button once", () => {
        const wrapper = mount(GButton as object, {
            props: { color: "blue" },
            attrs: { class: "consumer-class", style: "margin: 1px;" },
            global: localVue,
        });
        const button = wrapper.get("button");
        const classes = button.attributes("class")!.split(" ");

        expect(classes).toEqual(expect.arrayContaining(["g-button", "g-blue", "consumer-class"]));
        expect(new Set(classes).size).toBe(classes.length);
        expect(button.attributes("style")).toBe("margin: 1px;");
    });
});
