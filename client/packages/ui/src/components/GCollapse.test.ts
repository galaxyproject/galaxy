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

/**
 * There is no layout in the test DOM, so every height is 0 unless set here.
 * @param height - height of the content
 * @param clipped - height the collapse has while its transition runs
 */
function setContentHeight(height: number, clipped = 0) {
    vi.spyOn(Element.prototype, "scrollHeight", "get").mockReturnValue(Math.max(height, clipped));
    vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(clipped);
    vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(height);
}

/** Reports a resize of the observed elements when the test asks for it. */
class ManualResizeObserver {
    static instances: ManualResizeObserver[] = [];
    observed = new Set<Element>();

    constructor(private callback: () => void) {
        ManualResizeObserver.instances.push(this);
    }

    observe(element: Element) {
        this.observed.add(element);
    }

    unobserve(element: Element) {
        this.observed.delete(element);
    }

    disconnect() {
        this.observed.clear();
    }

    static get last() {
        return ManualResizeObserver.instances[ManualResizeObserver.instances.length - 1]!;
    }

    static resize() {
        ManualResizeObserver.instances.filter((observer) => observer.observed.size).forEach((o) => o.callback());
    }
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

    describe("while the open transition runs", () => {
        const CHILD = '<div class="child">details</div>';

        beforeEach(() => {
            ManualResizeObserver.instances = [];
            vi.stubGlobal("ResizeObserver", ManualResizeObserver);
            setContentHeight(190);
        });

        afterEach(() => {
            vi.unstubAllGlobals();
        });

        async function open(slot = CHILD) {
            const wrapper = await mountCollapse(false, slot);
            await setVisible(wrapper, true);
            expect(style(wrapper).height).toBe("190px");
            return wrapper;
        }

        it("follows content that changes height", async () => {
            const wrapper = await open();
            expect(ManualResizeObserver.last.observed).toEqual(new Set([wrapper.get(".child").element]));

            setContentHeight(168, 70);
            ManualResizeObserver.resize();
            expect(style(wrapper)).toEqual({ height: "168px", overflow: "hidden", display: "" });

            setContentHeight(230, 120);
            ManualResizeObserver.resize();
            expect(style(wrapper).height).toBe("230px");
            expect(wrapper.emitted()).not.toHaveProperty("shown");

            await wrapper.trigger("transitionend");
            expect(style(wrapper)).toEqual(SHOWN);
            expect(wrapper.emitted("shown")).toHaveLength(1);
        });

        it("follows content that is replaced", async () => {
            const wrapper = await open();

            const loaded = document.createElement("div");
            wrapper.element.replaceChildren(loaded);
            setContentHeight(168, 70);
            await flushPromises();
            expect(style(wrapper).height).toBe("168px");
            expect(ManualResizeObserver.last.observed).toContain(loaded);
        });

        it("is shown at once when the content got shorter than the collapse is by now", async () => {
            const wrapper = await open();

            setContentHeight(168, 180);
            ManualResizeObserver.resize();
            await flushPromises();
            expect(wrapper.classes()).toContain("g-collapse-shown");
            expect(style(wrapper)).toEqual(SHOWN);
            expect(events(wrapper)).toEqual(["show", "shown"]);
        });

        it("stops following after the time of one transition", async () => {
            const now = vi.spyOn(performance, "now").mockReturnValue(1000);
            const wrapper = await open();

            now.mockReturnValue(1349);
            setContentHeight(168, 70);
            ManualResizeObserver.resize();
            expect(style(wrapper).height).toBe("168px");

            // Content that keeps changing must not keep the transition from ending.
            now.mockReturnValue(1350);
            setContentHeight(230, 120);
            ManualResizeObserver.resize();
            expect(style(wrapper).height).toBe("168px");
            expect(ManualResizeObserver.last.observed.size).toBe(0);
        });

        it("stops following once it is shown", async () => {
            const wrapper = await open();

            await wrapper.trigger("transitionend");
            expect(ManualResizeObserver.last.observed.size).toBe(0);

            wrapper.element.replaceChildren(document.createElement("div"));
            await flushPromises();
            expect(style(wrapper)).toEqual(SHOWN);
            expect(wrapper.emitted("shown")).toHaveLength(1);
        });

        it("stops following when it closes", async () => {
            const wrapper = await open();

            await setVisible(wrapper, false);
            expect(ManualResizeObserver.last.observed.size).toBe(0);

            wrapper.element.replaceChildren(document.createElement("div"));
            setContentHeight(230, 120);
            await flushPromises();
            expect(style(wrapper).height).toBe("0px");
        });

        it("does not follow with reduced motion", async () => {
            setReducedMotion(true);
            const wrapper = await mountCollapse(false, CHILD);

            await setVisible(wrapper, true);
            expect(style(wrapper)).toEqual(SHOWN);
            expect(ManualResizeObserver.instances).toHaveLength(0);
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
