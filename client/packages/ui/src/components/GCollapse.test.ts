import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { h } from "vue";

import GCollapse from "./GCollapse.vue";

type Wrapper = Awaited<ReturnType<typeof mountCollapse>>;

/** Renders its details only while the collapse keeps the content active, like a history item does. */
const detailsSlot = ({ contentActive }: { contentActive: boolean }) =>
    contentActive ? h("div", { class: "details" }, "details") : null;

async function mountCollapse(visible: boolean, slot: string | typeof detailsSlot = "details") {
    const wrapper = mount(GCollapse, { props: { visible }, slots: { default: slot } });
    await flushPromises();
    return wrapper;
}

/** The height to open to is read in an animation frame. */
async function nextFrame() {
    await new Promise((resolve) => requestAnimationFrame(resolve));
    await flushPromises();
}

async function setVisible(wrapper: Wrapper, visible: boolean) {
    await wrapper.setProps({ visible });
    await nextFrame();
}

/** There is no layout in the test DOM, so every height is 0 unless set here. */
function setContentHeight(height: number) {
    vi.spyOn(Element.prototype, "scrollHeight", "get").mockReturnValue(height);
    vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(height);
}

function setReducedMotion(reduce: boolean) {
    vi.spyOn(window, "matchMedia").mockImplementation(
        (query) => ({ matches: reduce && query === "(prefers-reduced-motion: reduce)" }) as MediaQueryList,
    );
}

function style(wrapper: Wrapper) {
    const { height, overflow, display } = (wrapper.element as HTMLElement).style;
    return { height, overflow, display };
}

/** The events of the collapse, without the transitionend a test triggers on its element. */
function events(wrapper: Wrapper) {
    return Object.keys(wrapper.emitted()).filter((name) => name !== "transitionend");
}

const SHOWN = { height: "auto", overflow: "visible", display: "" };
const HIDDEN = { height: "", overflow: "", display: "none" };

describe("GCollapse", () => {
    beforeEach(() => {
        setContentHeight(100);
        setReducedMotion(false);
    });

    afterEach(() => {
        vi.restoreAllMocks();
    });

    it("is shown only once the open transition ends", async () => {
        const wrapper = await mountCollapse(false);

        await setVisible(wrapper, true);
        expect(wrapper.classes()).toContain("g-collapse-open");
        expect(wrapper.classes()).not.toContain("g-collapse-shown");
        expect(style(wrapper)).toEqual({ height: "100px", overflow: "hidden", display: "" });
        expect(wrapper.emitted()).not.toHaveProperty("shown");

        await wrapper.trigger("transitionend");
        expect(wrapper.classes()).toContain("g-collapse-shown");
        expect(style(wrapper)).toEqual(SHOWN);
        expect(events(wrapper)).toEqual(["show", "shown"]);
    });

    it("ignores transitionend from child elements", async () => {
        const wrapper = await mountCollapse(false, '<div class="child">details</div>');

        await setVisible(wrapper, true);
        await wrapper.get(".child").trigger("transitionend");
        expect(wrapper.classes()).not.toContain("g-collapse-shown");

        await wrapper.trigger("transitionend");
        expect(wrapper.classes()).toContain("g-collapse-shown");
    });

    it("stops being shown once it starts closing", async () => {
        const wrapper = await mountCollapse(true);
        expect(wrapper.classes()).toContain("g-collapse-shown");

        await setVisible(wrapper, false);
        expect(wrapper.classes()).not.toContain("g-collapse-shown");

        await wrapper.trigger("transitionend");
        expect(wrapper.classes()).not.toContain("g-collapse-shown");
    });

    it("keeps its content until the close transition ends", async () => {
        const wrapper = await mountCollapse(true, detailsSlot);

        await setVisible(wrapper, false);
        expect(wrapper.find(".details").exists()).toBe(true);
        expect(style(wrapper)).toEqual({ height: "0px", overflow: "hidden", display: "" });
        expect(wrapper.emitted()).not.toHaveProperty("hidden");

        await wrapper.trigger("transitionend");
        expect(wrapper.find(".details").exists()).toBe(false);
        expect(style(wrapper)).toEqual(HIDDEN);
        expect(events(wrapper)).toEqual(["hide", "hidden"]);
    });

    describe("with no height to animate", () => {
        // Nothing transitions then, so there is no transitionend to wait for.
        beforeEach(() => setContentHeight(0));

        it("is shown at once", async () => {
            const wrapper = await mountCollapse(false, detailsSlot);

            await setVisible(wrapper, true);
            expect(wrapper.classes()).toContain("g-collapse-shown");
            expect(style(wrapper)).toEqual(SHOWN);
            expect(events(wrapper)).toEqual(["show", "shown"]);
        });

        it("is hidden at once", async () => {
            const wrapper = await mountCollapse(true, detailsSlot);

            await setVisible(wrapper, false);
            expect(wrapper.find(".details").exists()).toBe(false);
            expect(style(wrapper)).toEqual(HIDDEN);
            expect(events(wrapper)).toEqual(["hide", "hidden"]);
        });

        it("does not open after it was closed in the same frame", async () => {
            const wrapper = await mountCollapse(false, detailsSlot);

            await wrapper.setProps({ visible: true });
            await setVisible(wrapper, false);
            expect(wrapper.classes()).not.toContain("g-collapse-shown");
            expect(style(wrapper)).toEqual(HIDDEN);
            expect(events(wrapper)).toEqual(["show", "hide", "hidden"]);
        });
    });

    describe("with reduced motion", () => {
        beforeEach(() => setReducedMotion(true));

        it("is shown without a transition", async () => {
            const wrapper = await mountCollapse(false, detailsSlot);

            await wrapper.setProps({ visible: true });
            expect(wrapper.classes()).toContain("g-collapse-open");
            expect(wrapper.classes()).toContain("g-collapse-shown");
            expect(wrapper.find(".details").exists()).toBe(true);
            expect(style(wrapper)).toEqual(SHOWN);
            expect(events(wrapper)).toEqual(["show", "shown"]);

            // No frame is left that would start a transition.
            await nextFrame();
            expect(style(wrapper)).toEqual(SHOWN);
        });

        it("is hidden without a transition", async () => {
            const wrapper = await mountCollapse(true, detailsSlot);

            await wrapper.setProps({ visible: false });
            expect(wrapper.classes()).not.toContain("g-collapse-open");
            expect(wrapper.classes()).not.toContain("g-collapse-shown");
            expect(wrapper.find(".details").exists()).toBe(false);
            expect(style(wrapper)).toEqual(HIDDEN);
            expect(events(wrapper)).toEqual(["hide", "hidden"]);
        });

        it("opens again after closing", async () => {
            const wrapper = await mountCollapse(false, detailsSlot);

            await wrapper.setProps({ visible: true });
            await wrapper.setProps({ visible: false });
            await wrapper.setProps({ visible: true });
            expect(wrapper.find(".details").exists()).toBe(true);
            expect(style(wrapper)).toEqual(SHOWN);
            expect(events(wrapper)).toEqual(["show", "shown", "hide", "hidden"]);
            expect(wrapper.emitted("shown")).toHaveLength(2);
        });
    });
});
