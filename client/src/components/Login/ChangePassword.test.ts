import { createTestingPinia } from "@pinia/testing";
import { getLocalVue, nth, withPlugins } from "@tests/vitest/helpers";
import { mount, type VueWrapper } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { afterEach, describe, expect, it, vi } from "vitest";

import { HttpResponse, useServerMock } from "@/api/client/__mocks__";

import ChangePassword from "./ChangePassword.vue";

const { server, http } = useServerMock();

/** Records the bodies posted to the legacy password change endpoint. */
function capturePasswordChanges() {
    const bodies: Record<string, unknown>[] = [];
    server.use(
        http.untyped.post("/user/change_password", async ({ request }) => {
            bodies.push((await request.json()) as Record<string, unknown>);
            return HttpResponse.json({});
        }),
    );
    return bodies;
}

function mountChangePassword(props: Record<string, string> = {}) {
    return mount(ChangePassword, {
        props: { messageText: "message_text", messageVariant: "message_variant", ...props },
        global: withPlugins(getLocalVue(), createTestingPinia({ createSpy: vi.fn })),
    });
}

/** Stubs the full-page reload that picks up the session after a successful change. */
function stubPageReload() {
    return vi.spyOn(window.location, "replace").mockImplementation(() => {});
}

async function submit(wrapper: VueWrapper) {
    await wrapper.find("button[type='submit']").trigger("submit");
    await flushPromises();
}

describe("ChangePassword", () => {
    afterEach(() => {
        vi.restoreAllMocks();
    });

    it("associates each password field with its visible label", async () => {
        const wrapper = mountChangePassword({ expiredUser: "expired_user" });
        const labels = wrapper.findAll("label");
        expect(labels.map((label) => label.text())).toEqual(["Current Password", "New Password", "Confirm password"]);
        const ids = labels.map((label) => label.attributes("for"));
        expect(new Set(ids).size).toBe(3);
        for (const id of ids) {
            expect(wrapper.find(`input[id="${id}"]`).attributes("type")).toBe("password");
        }
    });

    it("renders the password fields as GFormInput with their autocomplete hints", () => {
        const inputs = mountChangePassword({ expiredUser: "expired_user" }).findAll("input");

        expect(inputs.map((input) => input.attributes("autocomplete"))).toEqual([
            "current-password",
            "new-password",
            "new-password",
        ]);
        for (const input of inputs) {
            expect(input.classes()).toContain("g-form-input");
        }
    });

    it("renders the change password card with the message it was given", async () => {
        const wrapper = mountChangePassword();

        expect(wrapper.find(".card-header").text()).toBe("Change your password");
        expect(wrapper.find(".alert").text()).toBe("message_text");
    });

    it("posts the new password and its confirmation, then reloads home", async () => {
        const changes = capturePasswordChanges();
        const reload = stubPageReload();
        const wrapper = mountChangePassword();

        const inputs = wrapper.findAll("input");
        expect(inputs.length).toBe(2);
        expect(nth(inputs, 0).attributes("type")).toBe("password");
        expect(nth(inputs, 1).attributes("type")).toBe("password");
        await nth(inputs, 0).setValue("test_first_pwd");
        await nth(inputs, 1).setValue("test_second_pwd");
        await submit(wrapper);

        expect(changes).toHaveLength(1);
        expect(changes[0]).toMatchObject({ password: "test_first_pwd", confirm: "test_second_pwd" });
        expect(reload).toHaveBeenCalledExactlyOnceWith("/");
    });

    it("posts the reset token, the expired user's id and their current password", async () => {
        const changes = capturePasswordChanges();
        const reload = stubPageReload();
        const wrapper = mountChangePassword({ token: "test_token", expiredUser: "expired_user" });

        const currentPassword = wrapper.find("input");
        expect(currentPassword.attributes("type")).toBe("password");
        await currentPassword.setValue("current_password");
        await submit(wrapper);

        expect(changes).toHaveLength(1);
        expect(changes[0]).toMatchObject({ token: "test_token", id: "expired_user", current: "current_password" });
        expect(wrapper.find(".alert").text()).toBe("message_text");
        expect(reload).toHaveBeenCalledExactlyOnceWith("/");
    });
});
