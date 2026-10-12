import "@tests/vitest/mockHelpPopovers";

import { composeStories } from "@storybook/vue3-vite";
import { getFakeHistorySummary, getFakeRegisteredUser } from "@tests/test-data";
import { getFakeToolFormConfig } from "@tests/test-data/tools";
import { deferred } from "@tests/vitest/deferred";
import { createTestRouter, getLocalVue, withPlugins } from "@tests/vitest/helpers";
import { useStoryMount } from "@tests/vitest/stories";
import { enableAutoUnmount, mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { createPinia, disposePinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";

import { HttpResponse, useServerMock } from "@/api/client/__mocks__";
import MockCurrentHistory from "@/components/providers/MockCurrentHistory";
import { useToast } from "@/composables/toast";
import { useConfigStore } from "@/stores/configurationStore";
import { useHistoryStore } from "@/stores/historyStore";
import { seedCurrentHistory } from "@/stores/testUtils";
import { useUserStore } from "@/stores/userStore";

import * as componentStories from "./ToolForm.stories";

import ToolCard from "./ToolCard.vue";
import ToolForm from "./ToolForm.vue";
import FormDisplay from "@/components/Form/FormDisplay.vue";
import CompletionNotification from "@/components/Notifications/CompletionNotification.vue";

const { server, http } = useServerMock();

const localVue = getLocalVue();
const stories = composeStories(componentStories);
const mountStory = useStoryMount();

vi.mock("@/composables/userLocalStorageFromHashedId", async () => {
    const { ref } = await import("vue");
    return {
        useUserLocalStorageFromHashId: (_key: string, initialValue: unknown) => ref(initialValue),
    };
});

describe("ToolForm", () => {
    // Components must unmount before their stores are disposed.
    let disposeStores: (() => void) | undefined;
    afterEach(() => {
        disposeStores?.();
        disposeStores = undefined;
        useToast().clearToasts();
    });
    enableAutoUnmount(afterEach);

    // Keep the initial provider-arrival case: story decorators preload user and history.
    async function mountInitialToolForm() {
        const pinia = createPinia();
        // Select this Pinia before lookup: a testing Pinia otherwise overrides the explicit argument.
        setActivePinia(pinia);
        disposeStores = () => disposePinia(pinia);
        const userStore = useUserStore(pinia);
        const history = getFakeHistorySummary({ id: "fakeHistory" });
        const wrapper = mount(ToolForm, {
            props: {
                id: "tool_id",
                version: "version",
            },
            global: {
                ...withPlugins(localVue, pinia, createTestRouter()),
                stubs: {
                    ...localVue.stubs,
                    UserHistories: MockCurrentHistory(history),
                    FormDisplay: true,
                },
            },
        });
        // Exercise the initial loading state before the current user and history arrive.
        userStore.currentUser = getFakeRegisteredUser({ id: "fakeUser" });
        const historyStore = useHistoryStore(pinia);
        historyStore.setHistories([history]);
        seedCurrentHistory(history, pinia);
        await nextTick();
        vi.spyOn(historyStore, "startWatchingHistory").mockImplementation(() => {});
        await flushPromises();
        await vi.waitFor(() => expect(wrapper.find("[data-description='run tool button']").exists()).toBe(true));
        return { wrapper, userStore };
    }

    async function mountToolForm() {
        const outer = mountStory(stories.NoInputParameters, {
            props: { id: "tool_id", version: "version" },
            stubs: { FormDisplay: true },
        });
        const userStore = useUserStore();
        vi.spyOn(useHistoryStore(), "startWatchingHistory").mockImplementation(() => {});
        await flushPromises();
        return { wrapper: outer.getComponent(ToolForm), userStore };
    }

    function buildResponse(overrides = {}) {
        return {
            ...getFakeToolFormConfig(),
            id: "tool_id",
            name: "tool_name",
            version: "version",
            inputs: [],
            help: "help_text",
            help_format: "restructuredtext",
            creator: [{ class: "Person", givenName: "FakeName", familyName: "FakeSurname", email: "fakeEmail" }],
            ...overrides,
        };
    }

    function useBuildResponse(overrides = {}) {
        server.use(
            http.untyped.get("/api/tools/tool_id/build", ({ request }) => {
                const url = new URL(request.url);
                if (url.searchParams.get("tool_version") === "version") {
                    return HttpResponse.json(buildResponse(overrides));
                }
                return HttpResponse.json({});
            }),
        );
    }

    beforeEach(() => {
        // Reuse the same configuration, webhooks and citations seams for the provider-arrival mount.
        server.use(...Object.values(componentStories.default.parameters.msw.handlers));

        useBuildResponse();
        useToast().clearToasts();
    });

    it("shows the tool title, available actions, empty-input message, help, and creator", async () => {
        const { wrapper } = await mountInitialToolForm();
        const button = wrapper.get("[data-description='run tool button']");
        expect(button.attributes("data-title")).toBe("Run tool: tool_name (version)");
        const dropdown = wrapper.findAll(".dropdown-item");
        expect(dropdown.length).toBe(2);
        const noToolParametersAlert = wrapper.get("[data-description='no tool parameters']");
        expect(noToolParametersAlert.text()).toContain("This tool requires no input parameters and can be run as is.");
        const help = wrapper.get(".form-help");
        expect(help.text()).toBe("help_text");
        const creator = wrapper.get(".creative-work-creator");
        expect(creator.text()).toContain("FakeName FakeSurname");
    });

    it("submits the per-run completion notification choice through the legacy tool API", async () => {
        let submitted: any;
        server.use(
            http.untyped.post("/api/tools", async ({ request }) => {
                submitted = await request.json();
                return HttpResponse.json({ err_msg: "Submission captured" }, { status: 400 });
            }),
        );
        const { wrapper } = await mountToolForm();
        useConfigStore().setConfiguration({ ...useConfigStore().config, enable_notification_system: true });
        await flushPromises();
        expect(wrapper.findComponent(CompletionNotification).props("modelValue")).toBe(false);
        wrapper.findComponent(CompletionNotification).vm.$emit("update:modelValue", true);
        await flushPromises();
        wrapper.findComponent(FormDisplay).vm.$emit("onChange", {}, false);
        await wrapper.find("[data-description='run tool button']").trigger("click");
        await flushPromises();
        expect(submitted.inputs.send_notification).toBe(true);
        expect(submitted.inputs.send_email_notification).toBeUndefined();
    });

    describe("output changes", () => {
        const EARLIER_RUN = { out_file1: { rename: "earlier", add_tags: [], remove_tags: [], hide: false } };

        /** Serve a build per tool version, as for the rerun of a job; returns what Run submits. */
        function useRerun(buildsByVersion: Record<string, object>) {
            const submitted: { output_actions?: unknown }[] = [];
            server.use(
                http.untyped.get("/api/tools/tool_id/build", ({ request }) => {
                    const version = new URL(request.url).searchParams.get("tool_version") ?? "";
                    return HttpResponse.json(buildResponse({ version, ...buildsByVersion[version] }));
                }),
                http.untyped.post("/api/tools/outputs_preview", () =>
                    HttpResponse.json({
                        supported: true,
                        unsupported_reason: null,
                        job_count: 1,
                        outputs: [
                            { name: "out_file1", output_type: "data", format: "txt", hidden: false, dynamic: false },
                        ],
                    }),
                ),
                http.untyped.post("/api/tools", async ({ request }) => {
                    submitted.push((await request.json()) as { output_actions?: unknown });
                    return HttpResponse.json({ err_msg: "Submission captured" }, { status: 400 });
                }),
            );
            return submitted;
        }

        async function switchVersionAndRun(version: string | null) {
            const { wrapper } = await mountToolForm();
            wrapper.findComponent(FormDisplay).vm.$emit("onChange", {}, false);
            if (version) {
                // The version switcher lives in a dropdown of ToolCard.
                wrapper.findComponent(ToolCard).vm.$emit("onChangeVersion", version);
                await flushPromises();
            }
            await wrapper.find("[data-description='run tool button']").trigger("click");
            await flushPromises();
        }

        const rerunBuild = { has_parameters: true, output_names: ["out_file1"], job_output_actions: EARLIER_RUN };

        it("sends the earlier run's changes again", async () => {
            const submitted = useRerun({ version: rerunBuild });

            await switchVersionAndRun(null);

            expect(submitted.map((body) => body.output_actions)).toEqual([EARLIER_RUN]);
        });

        it("keeps the changes in the form when switching versions", async () => {
            const submitted = useRerun({
                version: rerunBuild,
                version2: {
                    ...rerunBuild,
                    job_output_actions: { out_file1: { ...EARLIER_RUN.out_file1, rename: "x" } },
                },
            });

            await switchVersionAndRun("version2");

            expect(submitted.map((body) => body.output_actions)).toEqual([EARLIER_RUN]);
        });

        it.each([
            { case: "a version without the output", version2: { has_parameters: true, output_names: ["other"] } },
            {
                case: "a version without typed parameters",
                version2: { has_parameters: false, output_names: ["out_file1"] },
            },
        ])("doesn't send them after switching to $case", async ({ version2 }) => {
            const submitted = useRerun({ version: rerunBuild, version2 });

            await switchVersionAndRun("version2");

            expect(submitted.map((body) => body.output_actions)).toEqual([undefined]);
        });
    });

    it("adds the executed tool to recent tools", async () => {
        const { wrapper, userStore } = await mountToolForm();
        wrapper.getComponent(FormDisplay).vm.$emit("onChange", {}, false);

        const button = wrapper.get("[data-description='run tool button']");
        await button.trigger("click");
        await flushPromises();

        expect(userStore.recentTools).toEqual(["tool_id"]);
    });

    it("moves an already recent tool to the front without duplicating it", async () => {
        const { wrapper, userStore } = await mountToolForm();
        userStore.recentTools = ["previous_tool", "tool_id"];
        wrapper.getComponent(FormDisplay).vm.$emit("onChange", {}, false);
        await wrapper.get("[data-description='run tool button']").trigger("click");
        await flushPromises();

        expect(userStore.recentTools).toEqual(["tool_id", "previous_tool"]);
    });

    it("shows loading while the tool build is pending for an existing history", async () => {
        const build = deferred<ReturnType<typeof buildResponse>>();
        server.use(http.untyped.get("/api/tools/tool_id/build", async () => HttpResponse.json(await build.promise)));
        try {
            const { wrapper } = await mountToolForm();
            expect(wrapper.get("[data-description='loading message']").text()).toBe("Loading Tool...");
            build.resolve(buildResponse());
            await flushPromises();
            expect(wrapper.get("[data-description='run tool button']").attributes("data-title")).toBe(
                "Run tool: tool_name (version)",
            );
        } finally {
            build.resolve(buildResponse());
            await flushPromises();
        }
    });

    it("preserves client-side validation errors when input changes without backend errors", async () => {
        useBuildResponse({ errors: {} });
        const { wrapper } = await mountToolForm();

        const formDisplay = wrapper.getComponent(FormDisplay);
        // Simulate steady state: no backend errors, but a client-side validation error
        // raised by FormDisplay (e.g. a required field was cleared).
        await formDisplay.vm.$emit("onValidation", ["multi_required", "Please provide a value for this option."]);
        // First onChange sets formConfigInitialized; second is the one under test.
        await formDisplay.vm.$emit("onChange", { multi_required: null }, false);
        await formDisplay.vm.$emit("onChange", { multi_required: null }, false);

        // Should NOT have been assigned null — that would cascade through props.errors
        // and wipe the client-side validation error before it can render.
        expect(formDisplay.props("errors")).toEqual({});
    });

    it("clears backend validation errors when input changes", async () => {
        useBuildResponse({ errors: { multi_required: "Backend rejected this value." } });
        const { wrapper } = await mountToolForm();

        const formDisplay = wrapper.getComponent(FormDisplay);
        // First onChange sets formConfigInitialized; second triggers the wipe.
        await formDisplay.vm.$emit("onChange", { multi_required: "alpha" }, false);
        await formDisplay.vm.$emit("onChange", { multi_required: "alpha" }, false);

        expect(formDisplay.props("errors")).toBeNull();
    });

    it("shows an error alert when tool submission returns an error message", async () => {
        // Preserve the original synthetic rejection; standalone stories use shipped tool models.
        const errorMessage = "New identifier [duplicate] appears twice in resulting collection.";
        server.use(
            http.untyped.post("/api/tools", () => {
                return HttpResponse.json({ err_msg: errorMessage }, { status: 400 });
            }),
        );
        const { wrapper } = await mountToolForm();
        wrapper.getComponent(FormDisplay).vm.$emit("onChange", {}, false);

        const button = wrapper.get("[data-description='run tool button']");
        await button.trigger("click");
        await flushPromises();

        expect(wrapper.text()).toContain(errorMessage);
    });

    it("reports a rejected form update and re-enables the form", async () => {
        const { toasts, clearToasts } = useToast();
        clearToasts();
        // Test-local 429 checks recovery independently of the endpoint's actual error statuses.
        server.use(
            http.untyped.post("/api/tools/tool_id/build", () => {
                return HttpResponse.json({ err_msg: "Rate limit exceeded" }, { status: 429 });
            }),
        );
        const { wrapper } = await mountToolForm();

        wrapper.getComponent(FormDisplay).vm.$emit("onChange", {}, true);
        await flushPromises();

        expect(toasts.value).toEqual([
            expect.objectContaining({
                message: "Rate limit exceeded",
                title: "Updating parameters failed",
                variant: "danger",
            }),
        ]);
        expect(wrapper.getComponent(ToolCard).props("disabled")).toBe(false);
        clearToasts();
    });

    it("keeps a map-over option loaded on a later page", async () => {
        const nested = { id: "hdca9", hid: 9, name: "nested", src: "hdca" };
        const nestedMapped = { ...nested, map_over_type: "list" };
        const collectionInput = (hdca: object[]) => ({ name: "f1", type: "data_collection", options: { hdca } });
        useBuildResponse({ inputs: [collectionInput([nested])] });
        const { wrapper } = await mountToolForm();
        server.use(
            http.untyped.post("/api/tools/tool_id/build", () => {
                return HttpResponse.json(buildResponse({ inputs: [collectionInput([nested, nestedMapped])] }));
            }),
        );

        wrapper.findComponent(FormDisplay).vm.$emit("load-more", { name: "f1", src: "hdca", offset: 1, limit: 1 });
        await flushPromises();

        const inputs = wrapper.findComponent(FormDisplay).props("inputs") as ReturnType<typeof collectionInput>[];
        expect(inputs[0]!.options.hdca).toEqual([nested, nestedMapped]);
    });
});
