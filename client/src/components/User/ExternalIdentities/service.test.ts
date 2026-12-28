import axios from "axios";
import { expect, it, vi } from "vitest";

import { disconnectIdentity } from "./service";

vi.mock("axios", () => ({ default: { delete: vi.fn() } }));

vi.mock("@/app", () => ({
    getGalaxyInstance: () => ({ session_csrf_token: "csrf" }),
}));

vi.mock("@/onload/loadConfig", () => ({ getAppRoot: () => "/galaxy/" }));

it.each(["google", "cilogon"])("disconnects a %s login by its id, with the CSRF token", async (provider) => {
    await disconnectIdentity({ id: "abc123", provider, email: "jane@example.edu" });

    expect(axios.delete).toHaveBeenCalledWith(`/galaxy/authnz/${provider}/disconnect/abc123`, {
        params: { session_csrf_token: "csrf" },
    });
});
