import { beforeEach, describe, expect, it, vi } from "vitest";
import type { RouteLocationNormalized } from "vue-router";

import { getGalaxyInstance } from "@/app";
import { redirectToUrl } from "@/utils/redirect";

import { redirectLoggedIn } from "./guards";

vi.mock("@/app");
vi.mock("@/utils/redirect", async (importOriginal) => ({
    ...(await importOriginal<object>()),
    redirectToUrl: vi.fn(),
}));

const LANDING_PATH = "/tool_landings/1234-5678?public=true";

function runGuard(query: RouteLocationNormalized["query"] = {}) {
    const route: RouteLocationNormalized = {
        path: "/login/start",
        fullPath: "/login/start",
        name: undefined,
        params: {},
        hash: "",
        query,
        matched: [],
        meta: {},
        redirectedFrom: undefined,
    };
    return redirectLoggedIn(route);
}

function setUser(id: string | null) {
    vi.mocked(getGalaxyInstance).mockReturnValue({
        user: { id },
        config: { allowed_login_redirect_hosts: ["tools.example.org"] },
    } as ReturnType<typeof getGalaxyInstance>);
}

describe("redirectLoggedIn", () => {
    beforeEach(() => {
        vi.resetAllMocks();
    });

    it("allows anonymous users to enter the login route", () => {
        setUser(null);
        expect(runGuard()).toBeUndefined();
    });

    it("allows entry when there is no Galaxy user at all", () => {
        vi.mocked(getGalaxyInstance).mockReturnValue({} as ReturnType<typeof getGalaxyInstance>);
        expect(runGuard()).toBeUndefined();
    });

    it("sends logged-in users home when no destination is pending", () => {
        setUser("f2db41e1fa331b3e");
        expect(runGuard()).toBe("/");
    });

    it("sends logged-in users to the pending destination, query string intact", () => {
        setUser("f2db41e1fa331b3e");
        expect(runGuard({ redirect: LANDING_PATH })).toBe(LANDING_PATH);
    });

    it.each([
        { name: "absolute URL", redirect: "https://evil.example.com/" },
        { name: "protocol-relative URL", redirect: "//evil.example.com/" },
    ])("sends logged-in users home instead of a $name", ({ redirect }) => {
        setUser("f2db41e1fa331b3e");

        expect(runGuard({ redirect })).toBe("/");
    });

    it("sends logged-in users on to an allowed external site", () => {
        setUser("f2db41e1fa331b3e");
        const target = "https://tools.example.org/back?item=1";

        expect(runGuard({ redirect: target })).toBe(false);
        expect(redirectToUrl).toHaveBeenCalledWith(target);
    });

    it("sends logged-in users home instead of returning to the login route", () => {
        setUser("f2db41e1fa331b3e");

        expect(runGuard({ redirect: "/login/start" })).toBe("/");
    });

    it("lets a logged-in user through when a password reset token is present", () => {
        setUser("f2db41e1fa331b3e");
        expect(runGuard({ token: "d2c18db6f9e2f1d27f2a03e8224fb610" })).toBeUndefined();
    });
});
