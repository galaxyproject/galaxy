import { enableAutoUnmount, mount, type VueWrapper } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";

import { sanitizeHtml } from "@/directives/sanitizeHtml";

import type { UpgradeMessage } from "./modules/utilities";

import StateUpgradeModal from "./StateUpgradeModal.vue";

const MODAL_CONTENT_SELECTOR = '[data-description="workflow state upgrade modal content"]';
const REVIEW_SELECTOR = '[data-description="workflow state upgrade review"]';
const FILLED_DEFAULTS_SELECTOR = '[data-description="workflow state upgrade filled defaults"]';
const FILLED_DEFAULTS_TOGGLE_SELECTOR = '[data-description="workflow state upgrade filled defaults toggle"]';
const OK_BUTTON_SELECTOR = '[data-description="workflow state upgrade modal ok"]';

enableAutoUnmount(afterEach);
afterEach(() => {
    vi.mocked(sanitizeHtml).mockReset();
    vi.mocked(sanitizeHtml).mockImplementation((html) => html ?? "");
});

function makeMessage(overrides: Partial<UpgradeMessage> = {}): UpgradeMessage {
    return {
        stepIndex: "2",
        name: "step name",
        details: ["my message 1", "my message 2"],
        iconType: "",
        label: "",
        ...overrides,
    };
}

const FILLED_DEFAULTS = [
    makeMessage({
        stepIndex: "1",
        name: "FastQC",
        details: ["Default for 'Adapter list': no value.", "Default for 'Kmers': '7'."],
    }),
    makeMessage({ stepIndex: "4", name: "MultiQC", details: ["Default for 'Report title': no value."] }),
];

async function mountWith(stateMessages: UpgradeMessage[], filledDefaults: UpgradeMessage[] = []) {
    const wrapper = mount(StateUpgradeModal, { props: { stateMessages, filledDefaults } });
    await nextTick();
    return wrapper;
}

async function dismiss(wrapper: VueWrapper) {
    wrapper.find("dialog").element.dispatchEvent(new Event("close"));
    await nextTick();
    expect(wrapper.find(MODAL_CONTENT_SELECTOR).exists()).toBe(false);
}

describe("StateUpgradeModal", () => {
    it("hides the content when there are no upgrade messages", async () => {
        const wrapper = await mountWith([]);
        expect(wrapper.find(MODAL_CONTENT_SELECTOR).exists()).toBe(false);
    });

    it("renders upgrade messages", async () => {
        const wrapper = await mountWith([makeMessage()]);
        expect(wrapper.find(MODAL_CONTENT_SELECTOR).exists()).toBe(true);
        expect(wrapper.find(".workflow-state-upgrade-step-summaries b").text()).toBe("Step 3: step name");
        expect(wrapper.findAll(".workflow-state-upgrade-step-details li").map((item) => item.text())).toEqual([
            "my message 1",
            "my message 2",
        ]);
    });

    it.each([
        {
            name: "reopens for new messages",
            newProps: { stateMessages: [makeMessage({ stepIndex: "3" })] },
            visible: true,
        },
        { name: "stays closed for empty messages", newProps: { stateMessages: [] }, visible: false },
        // The editor assigns filled defaults once the versions request returns, possibly after the dismissal.
        { name: "stays closed for empty filled defaults", newProps: { filledDefaults: [] }, visible: false },
    ])("$name after dismissal", async ({ newProps, visible }) => {
        const wrapper = await mountWith([makeMessage()]);
        await dismiss(wrapper);

        await wrapper.setProps(newProps);

        expect(wrapper.find(MODAL_CONTENT_SELECTOR).exists()).toBe(visible);
    });

    it("stays closed for empty messages after dismissing filled defaults", async () => {
        const wrapper = await mountWith([], FILLED_DEFAULTS);
        await dismiss(wrapper);

        await wrapper.setProps({ stateMessages: [] });

        expect(wrapper.find(MODAL_CONTENT_SELECTOR).exists()).toBe(false);
    });

    it("renders upgrade details through v-sanitize-html with the links profile", async () => {
        vi.mocked(sanitizeHtml).mockImplementation((html) => `<span class="sanitized">${html}</span>`);
        const detail =
            'Tool version changed, see <a href="https://toolshed.g2.bx.psu.edu" target="_blank">the Tool Shed</a>';
        const wrapper = await mountWith([makeMessage({ stepIndex: "1", name: "step", details: [detail] })]);

        expect(sanitizeHtml).toHaveBeenCalledWith(detail, "links");
        expect(wrapper.find(".workflow-state-upgrade-step-details .sanitized a").exists()).toBe(true);
    });

    it("summarizes filled defaults, collapsed, when there is nothing to review", async () => {
        const wrapper = await mountWith([], FILLED_DEFAULTS);

        expect(wrapper.text()).toContain("Default values filled in");
        expect(wrapper.find(REVIEW_SELECTOR).exists()).toBe(false);
        expect(wrapper.find(FILLED_DEFAULTS_SELECTOR).text()).toContain("Galaxy filled in 3 default values in 2 steps");
        const toggle = wrapper.find(FILLED_DEFAULTS_TOGGLE_SELECTOR);
        expect(toggle.attributes("aria-pressed")).toBe("false");
        expect(toggle.text()).toContain("Show values");

        await toggle.trigger("click");

        expect(toggle.attributes("aria-pressed")).toBe("true");
        expect(toggle.text()).toContain("Hide values");
    });

    it("keeps problems to review separate from filled defaults", async () => {
        const wrapper = await mountWith([makeMessage({ details: ["Tool version changed"] })], FILLED_DEFAULTS);

        expect(wrapper.text()).toContain("Issues loading this workflow");
        const review = wrapper.find(REVIEW_SELECTOR).text();
        expect(review).toContain("Tool version changed");
        expect(review).not.toContain("Adapter list");
        expect(wrapper.find(FILLED_DEFAULTS_SELECTOR).exists()).toBe(true);
    });

    it.each([
        { label: "Accept", messages: [], filledDefaults: FILLED_DEFAULTS, acceptances: 1 },
        { label: "Accept defaults", messages: [makeMessage()], filledDefaults: FILLED_DEFAULTS, acceptances: 1 },
        { label: "OK", messages: [makeMessage()], filledDefaults: [], acceptances: undefined },
    ])(
        "closes on $label and reports acceptance only for filled defaults",
        async ({ label, messages, filledDefaults, acceptances }) => {
            const wrapper = await mountWith(messages, filledDefaults);
            const okButton = wrapper.find(OK_BUTTON_SELECTOR);
            expect(okButton.text()).toBe(label);

            await okButton.trigger("click");

            expect(wrapper.find(MODAL_CONTENT_SELECTOR).exists()).toBe(false);
            expect(wrapper.emitted("accept")?.length).toBe(acceptances);
        },
    );

    it("does not report acceptance when closed without Accept", async () => {
        const wrapper = await mountWith([], FILLED_DEFAULTS);

        await dismiss(wrapper);

        expect(wrapper.emitted("accept")).toBeUndefined();
    });
});
