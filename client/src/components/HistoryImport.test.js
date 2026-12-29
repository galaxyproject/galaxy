import { createTestRouter, getLocalVue, wait } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useServerMock } from "@/api/client/__mocks__";
import { waitOnJob } from "@/components/JobStates/wait";

import HistoryImport from "./HistoryImport.vue";

const localVue = getLocalVue();
const router = createTestRouter();

const TEST_JOB_ID = "job123789";
const TEST_SOURCE_URL = "http://galaxy.example/import";

vi.mock("@/components/JobStates/wait", () => ({
    waitOnJob: vi.fn(),
}));

const { server, http } = useServerMock();

describe("HistoryImport.vue", () => {
    let wrapper;

    beforeEach(async () => {
        server.use(
            http.get("/api/remote_files/plugins", ({ response }) => {
                return response(200).json([
                    {
                        id: "_ftp",
                        type: "gxftp",
                        uri_root: "gxftp://",
                        label: "FTP Directory",
                        doc: "Galaxy User's FTP Directory",
                        writable: false,
                        browsable: true,
                        supports: {
                            pagination: false,
                            search: false,
                            sorting: false,
                        },
                    },
                ]);
            }),
        );

        wrapper = mount(HistoryImport, {
            props: {},
            global: localVue,
            router,
        });
        await flushPromises();
    });

    it("should render a form with submit disabled because inputs empty", async () => {
        expect(wrapper.find(".import-button").exists()).toBeTruthy();
        expect(wrapper.find(".import-button").attributes("aria-disabled")).toBeTruthy();
        expect(wrapper.vm.importReady).toBeFalsy();
    });

    it("should allow import when URL available", async () => {
        await wrapper.setData({
            sourceURL: TEST_SOURCE_URL,
        });
        expect(wrapper.vm.importReady).toBeTruthy();
    });

    it.each([
        ["externalUrl", "input[type=url]", "Archived History URL"],
        ["upload", "input[type=file]", "Archived History File"],
    ])("labels the %s field", async (importType, selector, label) => {
        await wrapper.setData({ importType });
        const id = wrapper.get(selector).attributes("id");
        const labels = wrapper.findAll(`label[for="${id}"]`).map((element) => element.text());
        expect(labels).toContain(label);
    });

    it("should require an URI if that is the import type", async () => {
        await wrapper.setData({
            sourceURL: TEST_SOURCE_URL,
            importType: "sourceRemoteFilesUri",
        });
        expect(wrapper.vm.importReady).toBeFalsy();
    });

    it("should post to create a new history and wait on job when submitted", async () => {
        await wrapper.setData({
            sourceURL: TEST_SOURCE_URL,
        });
        let formData;

        server.use(
            http.post("/api/histories", async ({ response, request }) => {
                formData = await request.formData();
                return response(200).json({ job_id: TEST_JOB_ID });
            }),
        );

        let then;
        vi.mocked(waitOnJob).mockReturnValue(
            new Promise((then_) => {
                then = then_;
            }),
        );
        wrapper.vm.submit();
        await flushPromises();
        expect(formData.get("archive_source")).toBe(TEST_SOURCE_URL);
        expect(wrapper.vm.waitingOnJob).toBeTruthy();

        // complete job and make sure waitingOnJob is false and complete is true
        then({ state: "ok" });
        await flushPromises();
        expect(wrapper.vm.waitingOnJob).toBeFalsy();
        expect(wrapper.vm.complete).toBeTruthy();
    });

    it("posts the import when the form is submitted, without leaving the page", async () => {
        await wrapper.get("input[type=url]").setValue(TEST_SOURCE_URL);
        let formData;
        server.use(
            http.post("/api/histories", async ({ response, request }) => {
                formData = await request.formData();
                return response(200).json({ job_id: TEST_JOB_ID });
            }),
        );
        vi.mocked(waitOnJob).mockReturnValue(new Promise(() => {}));

        const submit = new Event("submit", { cancelable: true });
        wrapper.get("form").element.dispatchEvent(submit);
        await flushPromises();

        expect(submit.defaultPrevented).toBe(true);
        expect(formData.get("archive_source")).toBe(TEST_SOURCE_URL);
    });

    it("switches the import source from a labelled radio group", async () => {
        const group = wrapper.find("[role=radiogroup]");
        const legend = group.find("legend");
        expect(legend.text()).toBe("How would you like to specify the history archive?");
        expect(group.attributes("aria-labelledby")).toBe(legend.attributes("id"));
        const radios = group.findAll("input[type=radio]");
        expect(radios.map((radio) => radio.attributes("value"))).toEqual(["externalUrl", "upload", "remoteFilesUri"]);
        expect(radios[0].element.checked).toBe(true);
        expect(wrapper.find("input[type=file]").exists()).toBe(false);
        await radios[1].setValue(true);
        expect(wrapper.find("input[type=file]").exists()).toBe(true);
        expect(wrapper.find("input[type=url]").exists()).toBe(false);
    });

    it("enables import when an archive URL is typed into the URL GFormInput", async () => {
        const input = wrapper.get("input[type=url]");
        expect(input.classes()).toContain("g-form-input");
        await input.setValue(TEST_SOURCE_URL);
        expect(wrapper.vm.sourceURL).toBe(TEST_SOURCE_URL);
        expect(wrapper.find(".import-button").attributes("aria-disabled")).toBeFalsy();
    });

    it("warns about shared history imports", async () => {
        const input = wrapper.find("input[type=url]");
        await input.setValue("https://usegalaxy.org/u/some_user/h/exported_history");

        await wait(210);

        const alert = wrapper.find(".alert");
        expect(alert.classes()).toContain("alert-warning");
        expect(alert.text()).toContain(
            "It looks like you are trying to import a published history from another galaxy instance",
        );

        // Link to the GTN
        const link = alert.find("a");
        expect(link.text()).toContain("GTN");
    });
});
