import { createTestingPinia } from "@pinia/testing";
import { getLocalVue, injectTestRouter, nth } from "@tests/vitest/helpers";
import { mount, type VueWrapper } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { HttpResponse, useServerMock } from "@/api/client/__mocks__";
import { sanitizeHtml } from "@/directives/sanitizeHtml";

import MountTarget from "./RegisterForm.vue";

const localVue = getLocalVue(true);
const router = injectTestRouter(localVue);
const { server, http } = useServerMock();

// const SELECTORS = {
//     LOGIN_TOGGLE: "[id=login-toggle]",
// };

interface PostRequest {
    url: string;
    data: Record<string, unknown>;
}

let postRequests: PostRequest[] = [];

describe("RegisterForm", () => {
    let wrapper: VueWrapper;

    beforeEach(() => {
        postRequests = [];
        server.use(
            http.untyped.post(/.*/, async ({ request }) => {
                const data = (await request.json()) as Record<string, unknown>;
                postRequests.push({ url: request.url, data });
                return HttpResponse.json({});
            }),
        );

        const pinia = createTestingPinia({ createSpy: vi.fn, stubActions: false });

        wrapper = mount(MountTarget as object, {
            props: {
                sessionCsrfToken: "sessionCsrfToken",
            },
            global: localVue,
            pinia,
            router,
        });
    });

    it("basics", async () => {
        const cardHeader = wrapper.find(".card-header");
        // Type assertion needed: custom matcher types not recognized with explicit vitest imports
        (expect(cardHeader.text()) as any).toBeLocalizationOf("Create a Galaxy account");

        const inputs = wrapper.findAll("input");
        expect(inputs.length).toBe(4);

        const usernameField = nth(inputs, 0);
        expect(usernameField.attributes("type")).toBe("text");
        await usernameField.setValue("test_user");

        const pwdField = nth(inputs, 1);
        expect(pwdField.attributes("type")).toBe("password");
        await pwdField.setValue("test_pwd");

        const submitButton = wrapper.find("button[type='submit']");
        await submitButton.trigger("submit");
        await flushPromises();

        expect(postRequests.length).toBe(1);
        expect(postRequests[0]?.data.email).toBe("test_user");
        expect(postRequests[0]?.data.password).toBe("test_pwd");
    });

    it("renders the account fields as GFormInput with their names and autocomplete hints", () => {
        const fields = ["email", "password", "confirm", "username"].map((name) => ({
            name,
            input: wrapper.get(`input[name='${name}']`),
        }));
        for (const { name, input } of fields) {
            expect(input.classes()).toContain("g-form-input");
            expect(input.attributes("id")).toBe(`register-form-${name}`);
            expect(input.attributes("required")).toBeDefined();
        }
        expect(wrapper.get("input[name='password']").attributes("autocomplete")).toBe("new-password");
        expect(wrapper.get("input[name='confirm']").attributes("autocomplete")).toBe("new-password");
    });

    it("sends the mailing list subscription when its checkbox is checked", async () => {
        await wrapper.setProps({ mailingJoinAddr: "announce@example.org", serverMailConfigured: true });

        await wrapper.get("input#register-form-subscribe").setValue(true);
        await wrapper.get("input#register-form-email").setValue("test_user");

        await wrapper.get("button[type='submit']").trigger("submit");
        await flushPromises();

        expect(postRequests.length).toBe(1);
        expect(postRequests[0]?.data.subscribe).toBe(true);
    });

    // TODO: Changing the original `<a>` to a `GLink` has made it so that the link never appears in the wrapper.
    // it("switching from Register to Login", async () => {
    //     const cardHeader = await wrapper.find(".card-header");
    //     // TODO: fix typing, see note in ExportForm.test.ts
    //     (expect(cardHeader.text()) as any).toBeLocalizationOf("Create a Galaxy account");

    //     const loginToggle = wrapper.find(SELECTORS.LOGIN_TOGGLE); // TODO: Never appears because of the GLink change
    //     expect(loginToggle.exists()).toBeTruthy();

    //     await wrapper.setProps({ hideLoginLink: true });
    //     const missingToggle = wrapper.find(SELECTORS.LOGIN_TOGGLE);
    //     expect(missingToggle.exists()).toBeFalsy();
    // });

    it("renders the configured registration warning as written", async () => {
        vi.mocked(sanitizeHtml).mockClear();
        const message = 'Read the <a href="https://example.org/terms" target="_blank">terms</a>';
        await wrapper.setProps({ registrationWarningMessage: message });
        expect(sanitizeHtml).not.toHaveBeenCalledWith(message, expect.anything());
        expect(wrapper.find(".alert span").element.innerHTML).toBe(message);
    });
});
