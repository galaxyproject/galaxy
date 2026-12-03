import { createTestingPinia } from "@pinia/testing";
import { getFakeRegisteredUser } from "@tests/test-data";
import { getLocalVue } from "@tests/vitest/helpers";
import { mount, shallowMount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { createPinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ref } from "vue";

import { useServerMock } from "@/api/client/__mocks__";
import type { WorkflowStepTyped } from "@/api/workflows";
import { resetMockConfig, setMockConfig } from "@/composables/__mocks__/config";
import { useUserStore } from "@/stores/userStore";

import WorkflowInvocationFeedback from "./WorkflowInvocationFeedback.vue";
import WorkflowInvocationStep from "./WorkflowInvocationStep.vue";
import GAlert from "@/components/BaseComponents/GAlert.vue";

vi.mock("@/composables/config");

vi.mock("@/composables/useWorkflowInstance", () => ({
    useWorkflowInstance: () => ({
        workflow: ref({ id: "workflow_id", version: 0, steps: {} }),
        loading: ref(false),
        error: ref(null),
    }),
}));

const mocks = vi.hoisted(() => ({
    steps: undefined as Record<number, Pick<WorkflowStepTyped, "id" | "type">> | undefined,
    load: vi.fn(),
}));
vi.mock("@/composables/useInvocationGraph", async () => ({
    ...(await vi.importActual("@/composables/useInvocationGraph")),
    useInvocationGraph: () => ({
        steps: ref(mocks.steps),
        loading: ref(false),
        loadInvocationGraph: mocks.load,
    }),
}));

const localVue = getLocalVue();
const { server, http } = useServerMock();

function mountFeedback(userEmail = "user@example.org") {
    const pinia = createPinia();
    const wrapper = mount(WorkflowInvocationFeedback as object, {
        props: {
            invocationId: "invocation_id",
            invocation: { id: "invocation_id", workflow_id: "workflow_id", steps: [] },
            stepsJobsSummary: [],
            invocationMessages: [],
        },
        global: localVue,
        pinia,
    });
    const userStore = useUserStore();
    userStore.currentUser = getFakeRegisteredUser({ email: userEmail });
    return wrapper;
}

describe("WorkflowInvocationFeedback", () => {
    beforeEach(() => {
        resetMockConfig();
        mocks.steps = undefined;
        mocks.load.mockReset();
        mocks.load.mockResolvedValue(undefined);
    });

    it("shows a warning when the steps with errors fail to load", async () => {
        mocks.load.mockRejectedValue(new Error("429 Too Many Requests"));
        const wrapper = shallowMount(WorkflowInvocationFeedback as object, {
            propsData: {
                invocationId: "invocation_id",
                invocation: { id: "invocation_id", workflow_id: "workflow_id", steps: [] },
                stepsJobsSummary: [],
                invocationMessages: [],
            },
            localVue,
            pinia: createTestingPinia({ createSpy: vi.fn }),
        });
        await flushPromises();

        const alert = wrapper.findComponent(GAlert);
        expect(alert.props("variant")).toBe("warning");
        expect(alert.text()).toContain("429 Too Many Requests");
    });

    it("matches failed job summaries by workflow order when invocation steps arrive out of order", async () => {
        mocks.steps = { 0: { id: 0, type: "tool" }, 1: { id: 1, type: "tool" } };
        mocks.load.mockResolvedValue(undefined);
        const wrapper = shallowMount(WorkflowInvocationFeedback as object, {
            propsData: {
                invocationId: "inv1",
                invocation: {
                    id: "inv1",
                    workflow_id: "wf1",
                    steps: [
                        { id: "is1", order_index: 1, job_id: "failed" },
                        { id: "is0", order_index: 0, job_id: "ok" },
                    ],
                },
                stepsJobsSummary: [
                    { id: "failed", model: "Job", states: { error: 1 }, populated_state: "ok" },
                    { id: "ok", model: "Job", states: { ok: 1 }, populated_state: "ok" },
                ],
                invocationMessages: [],
            },
            localVue,
            pinia: createTestingPinia({ createSpy: vi.fn }),
        });
        await flushPromises();
        const cards = wrapper.findAllComponents(WorkflowInvocationStep);
        expect(cards).toHaveLength(1);
        expect(cards[0]!.props("workflowStep").id).toBe(1);
        wrapper.unmount();
    });

    it("renders the report form when invocation error reports are enabled", async () => {
        setMockConfig({ enable_user_invocation_error_reports: true });
        const wrapper = mountFeedback();
        await flushPromises();

        expect(wrapper.find("#email-report-form").exists()).toBe(true);
        expect(wrapper.find("[data-description='error-reporting-disabled']").exists()).toBe(false);
    });

    it("hides report form and shows admin contact note without support link when disabled", async () => {
        setMockConfig({ enable_user_invocation_error_reports: false, support_url: "" });
        const wrapper = mountFeedback();
        await flushPromises();

        expect(wrapper.find("#email-report-form").exists()).toBe(false);
        const disabledNote = wrapper.find("[data-description='error-reporting-disabled']");
        expect(disabledNote.exists()).toBe(true);
        expect(disabledNote.text()).toContain("contact the instance administrators");
        expect(disabledNote.find("a").exists()).toBe(false);
    });

    it("shows support link when invocation error reports are disabled and support_url is set", async () => {
        setMockConfig({
            enable_user_invocation_error_reports: false,
            support_url: "https://support.example.org",
        });
        const wrapper = mountFeedback();
        await flushPromises();

        expect(wrapper.find("#email-report-form").exists()).toBe(false);
        const disabledNote = wrapper.find("[data-description='error-reporting-disabled']");
        expect(disabledNote.exists()).toBe(true);
        const link = disabledNote.find("a");
        expect(link.exists()).toBe(true);
        expect(link.attributes("href")).toBe("https://support.example.org");
    });

    it("displays danger message returned from invocation error endpoint and keeps form visible", async () => {
        setMockConfig({ enable_user_invocation_error_reports: true });
        server.use(
            http.post("/api/invocations/{invocation_id}/error", ({ response }) => {
                return response(200).json({
                    messages: [["Mail is not configured for this Galaxy instance", "danger"]],
                });
            }),
        );

        const wrapper = mountFeedback();
        await flushPromises();

        await wrapper.find("#email-report-submit").trigger("click");
        await flushPromises();

        expect(wrapper.text()).toContain("Mail is not configured for this Galaxy instance");
        expect(wrapper.find("#email-report-form").exists()).toBe(true);
    });

    it("displays success message returned from invocation error endpoint and hides form", async () => {
        setMockConfig({ enable_user_invocation_error_reports: true });
        server.use(
            http.post("/api/invocations/{invocation_id}/error", ({ response }) => {
                return response(200).json({
                    messages: [["Your workflow error report has been sent", "success"]],
                });
            }),
        );

        const wrapper = mountFeedback();
        await flushPromises();

        await wrapper.find("#email-report-submit").trigger("click");
        await flushPromises();

        expect(wrapper.text()).toContain("Your workflow error report has been sent");
        expect(wrapper.find("#email-report-form").exists()).toBe(false);
    });

    it("displays fallback success message and hides form when invocation error endpoint returns no messages", async () => {
        setMockConfig({ enable_user_invocation_error_reports: true });
        server.use(
            http.post("/api/invocations/{invocation_id}/error", ({ response }) => {
                return response(200).json({
                    messages: [],
                });
            }),
        );

        const wrapper = mountFeedback();
        await flushPromises();

        await wrapper.find("#email-report-submit").trigger("click");
        await flushPromises();

        const successAlert = wrapper.findAllComponents(GAlert).find((alert) => alert.props("variant") === "success");
        expect(successAlert).toBeDefined();
        expect(successAlert?.text()).toContain("Your email has been sent successfully. Thank you for your report.");
        expect(wrapper.find("#email-report-form").exists()).toBe(false);
    });
});
