import { createTestingPinia } from "@pinia/testing";
import { getLocalVue, injectTestRouter, nth, withPlugins } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { HttpResponse, useServerMock } from "@/api/client/__mocks__";
import { sanitizeHtml } from "@/directives/sanitizeHtml";

import MountTarget from "./LoginForm.vue";

const localVue = getLocalVue(true);
const router = injectTestRouter(localVue);
const testingPinia = createTestingPinia({ createSpy: vi.fn, stubActions: false });

const { server, http } = useServerMock();

const SELECTORS = {
    REGISTER_TOGGLE: "[id=register-toggle]",
    REGISTRATION_DISABLED: "[data-description='registration disabled message']",
};

interface PostRequest {
    url: string;
    data: Record<string, unknown>;
}

let postRequests: PostRequest[] = [];
let loginResponse: Record<string, unknown> = {};

async function mountLoginForm() {
    const wrapper = mount(MountTarget, {
        props: {
            sessionCsrfToken: "sessionCsrfToken",
        },
        global: {
            ...withPlugins(localVue, testingPinia, router),
            stubs: { ...localVue.stubs, ExternalLogin: true },
        },
    });

    return wrapper;
}

describe("LoginForm", () => {
    beforeEach(() => {
        postRequests = [];
        loginResponse = {};
        server.use(
            http.get("/api/configuration", ({ response }) => {
                return response.untyped(HttpResponse.json({ oidc: { cilogon: false } }));
            }),
            http.untyped.post(/.*\/user\/login.*/, async ({ request }) => {
                const url = request.url;
                const data = (await request.json()) as Record<string, unknown>;
                postRequests.push({ url, data });
                return HttpResponse.json(loginResponse);
            }),
        );
    });

    it("submits new account confirmation with the session CSRF token", async () => {
        let confirmationBody: URLSearchParams | undefined;
        server.use(
            http.untyped.post(/.*\/authnz\/keycloak\/create_user$/, async ({ request }) => {
                confirmationBody = new URLSearchParams(await request.text());
                return HttpResponse.json({ redirect_uri: "/" });
            }),
        );
        const navigate = vi.spyOn(window.location, "assign").mockImplementation(() => {});
        const previousSearch = window.location.search;
        Object.defineProperty(window.location, "search", {
            configurable: true,
            writable: true,
            value: "?confirm=true&provider=keycloak&confirmation_id=pending",
        });
        try {
            const wrapper = await mountLoginForm();
            await flushPromises();
            await wrapper.find("input[type='checkbox']").setValue(true);
            await wrapper.find("button[name='confirm']").trigger("click");
            await flushPromises();
            expect(confirmationBody?.get("session_csrf_token")).toBe("sessionCsrfToken");
            expect(confirmationBody?.get("confirmation_id")).toBe("pending");
            wrapper.unmount();
        } finally {
            navigate.mockRestore();
            Object.defineProperty(window.location, "search", {
                configurable: true,
                writable: true,
                value: previousSearch,
            });
        }
    });

    it("basics", async () => {
        const wrapper = await mountLoginForm();

        const cardHeader = wrapper.find(".card-header");
        expect(cardHeader.text()).toBe("Welcome to Galaxy, please log in");

        const inputs = wrapper.findAll("input");
        expect(inputs.length).toBe(2);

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
        expect(postRequests[0]?.data.login).toBe("test_user");
        expect(postRequests[0]?.data.password).toBe("test_pwd");
    });

    it("renders the login and password fields as GFormInput with their names and autocomplete", async () => {
        const wrapper = await mountLoginForm();

        const login = wrapper.find("#login-form-name");
        expect(login.classes()).toContain("g-form-input");
        expect(login.attributes("name")).toBe("login");
        expect(login.attributes("required")).toBeDefined();

        const password = wrapper.find("#login-form-password");
        expect(password.classes()).toContain("g-form-input");
        expect(password.attributes("name")).toBe("password");
        expect(password.attributes("type")).toBe("password");
        expect(password.attributes("autocomplete")).toBe("current-password");
        expect(password.classes()).not.toContain("g-invalid");
    });

    it("marks the password field invalid after the server rejects the password", async () => {
        server.use(
            http.untyped.post(/.*\/user\/login.*/, () =>
                HttpResponse.json({ err_msg: "Invalid password." }, { status: 400 }),
            ),
        );
        const wrapper = await mountLoginForm();

        await wrapper.find("#login-form-name").setValue("test_user");
        await wrapper.find("#login-form-password").setValue("wrong");
        await wrapper.find("form").trigger("submit");
        await flushPromises();

        expect(wrapper.find("#login-form-password").classes()).toContain("g-invalid");
    });

    it("prefills the password reset route with the entered email", async () => {
        const push = vi.spyOn(router, "push").mockImplementation(async () => {});
        const wrapper = mount(MountTarget, {
            props: {
                sessionCsrfToken: "sessionCsrfToken",
                showResetLink: true,
            },
            global: {
                ...withPlugins(localVue, testingPinia, router),
                stubs: { ...localVue.stubs, ExternalLogin: true },
            },
        });

        await wrapper.find("#login-form-name").setValue("test@example.com");
        await wrapper.find("#reset-password-link").trigger("click");

        expect(push).toHaveBeenCalledWith({
            path: "/login/reset_password",
            query: { email: "test@example.com" },
        });
        push.mockRestore();
    });

    it("keeps the password reset link from submitting the form", async () => {
        const wrapper = await mountLoginForm();
        expect(wrapper.find("#reset-password-link").attributes("type")).toBe("button");
    });

    it("routes expired-password responses to the current-password form", async () => {
        loginResponse = { expired_user: "expired-user-id" };
        const push = vi.spyOn(router, "push").mockImplementation(async () => {});
        const wrapper = await mountLoginForm();

        await wrapper.find("#login-form-name").setValue("test_user");
        await wrapper.find("#login-form-password").setValue("test_pwd");
        await wrapper.find("button[type='submit']").trigger("submit");
        await flushPromises();

        expect(push).toHaveBeenCalledWith({
            path: "/login/start",
            query: { expired_user: "expired-user-id" },
        });
        push.mockRestore();
    });

    it("props", async () => {
        const wrapper = await mountLoginForm();

        expect(wrapper.findAll(SELECTORS.REGISTER_TOGGLE).length).toBe(0); // TODO: Never appears because of the GLink change
        expect(wrapper.find(SELECTORS.REGISTRATION_DISABLED).exists()).toBeTruthy();

        await wrapper.setProps({
            allowUserCreation: true,
            enableOidc: true,
            showWelcomeWithLogin: true,
            welcomeUrl: "welcome_url",
        });

        expect(wrapper.find(SELECTORS.REGISTRATION_DISABLED).exists()).toBeFalsy();
        // TODO: Changing the original `<a>` to a `GLink` has made it so that the link never appears in the wrapper.
        //       Currentlly, we confirm its existence by checking the fact that the disabled message is not there.
        // const registerToggle = wrapper.find(SELECTORS.REGISTER_TOGGLE);
        // expect(registerToggle.exists()).toBeTruthy();
        // const register = wrapper.find(SELECTORS.REGISTER_TOGGLE);
        // (expect(register.text()) as any).toBe("Register here.");

        const welcomePage = wrapper.find("iframe");
        expect(welcomePage.attributes("src")).toBe("welcome_url");
        await flushPromises();
    });

    it("hides register link when local accounts are disabled", async () => {
        const wrapper = await mountLoginForm();

        await wrapper.setProps({
            allowUserCreation: true,
            disableLocalAccounts: true,
        });

        expect(wrapper.findAll(SELECTORS.REGISTER_TOGGLE).length).toBe(0);
        expect(wrapper.find(SELECTORS.REGISTRATION_DISABLED).exists()).toBeTruthy();
    });

    it("follows the redirect the server returns without re-encoding it", async () => {
        const target = "https://tools.example.org/back?next=%2Fx";
        server.use(http.untyped.post(/.*\/user\/login.*/, () => HttpResponse.json({ redirect: target })));
        const originalHref = window.location.href;
        try {
            const wrapper = await mountLoginForm();
            const inputs = wrapper.findAll("input");
            await inputs[0]!.setValue("user@example.org");
            await inputs[1]!.setValue("test_pwd");
            await wrapper.find("form").trigger("submit");
            await flushPromises();
            expect(window.location.href).toBe(target);
        } finally {
            window.location.href = originalHref;
        }
    });

    it("connect external provider", async () => {
        const external_email = "test@test.com";
        const provider_id = "test_provider";
        const provider_label = "Provider";

        // Mock window.location.search by overriding the property
        const originalSearch = window.location.search;
        Object.defineProperty(window.location, "search", {
            configurable: true,
            writable: true,
            value: `?connect_external_email=${external_email}&connect_external_provider=${provider_id}&connect_external_label=${provider_label}`,
        });

        const wrapper = await mountLoginForm();

        expect(wrapper.find(".card-header").exists()).toBe(false);

        const alert = wrapper.find(".alert");
        expect(alert.classes()).toContain("alert-info");
        expect(alert.text()).toContain(`There already exists a user with the email ${external_email}`);
        expect(alert.text()).toContain(`In order to associate this account with ${provider_label}`);

        const inputs = wrapper.findAll("input");
        expect(inputs.length).toBe(2);

        const usernameField = nth(inputs, 0);
        expect(usernameField.attributes("type")).toBe("text");
        expect((usernameField.element as HTMLInputElement).disabled).toBe(true);
        expect((usernameField.element as HTMLInputElement).value).not.toBe("");
        expect((usernameField.element as HTMLInputElement).value).toContain(external_email);

        const pwdField = nth(inputs, 1);
        expect(pwdField.attributes("type")).toBe("password");
        expect((pwdField.element as HTMLInputElement).value).toBe("");

        await pwdField.setValue("test_pwd");

        const submitButton = wrapper.find("button[type='submit']");

        await submitButton.trigger("submit");
        await flushPromises();

        expect(postRequests.length).toBe(1);
        expect(postRequests[0]?.data.login).toBe(external_email);
        expect(postRequests[0]?.data.password).toBe("test_pwd");
        expect(postRequests[0]?.url).toContain("/user/login");

        // Restore original search
        Object.defineProperty(window.location, "search", {
            configurable: true,
            writable: true,
            value: originalSearch,
        });
    });

    it("renders message from query params", async () => {
        const originalHref = window.location.href;
        window.location.href = `${window.location.origin}/login/start?message=auth-error&status=info`;

        const wrapper = await mountLoginForm();
        await flushPromises();

        const alert = wrapper.find(".alert");
        expect(alert.exists()).toBe(true);
        expect(alert.text()).toContain("auth-error");
        expect(alert.classes()).toContain("alert-info");

        window.location.href = originalHref;
    });

    it("renders the message through v-sanitize-html", async () => {
        const originalHref = window.location.href;
        window.location.href = `${window.location.origin}/login/start?message=${encodeURIComponent("<b>note</b>")}`;
        vi.mocked(sanitizeHtml).mockClear();

        const wrapper = await mountLoginForm();
        await flushPromises();

        expect(sanitizeHtml).toHaveBeenCalledWith("<b>note</b>", "default");
        expect(wrapper.find(".alert b").text()).toBe("note");

        window.location.href = originalHref;
    });
});
