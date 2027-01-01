import axios, { type AxiosInstance } from "axios";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { disableXsrfCookieLookup } from "./xsrfCookie";

describe("disableXsrfCookieLookup", () => {
    let send: ReturnType<typeof vi.spyOn>;

    beforeEach(() => {
        send = vi.spyOn(XMLHttpRequest.prototype, "send").mockImplementation(() => {});
        // A cookie read that is still pending when the page goes away.
        vi.stubGlobal("cookieStore", { get: () => new Promise(() => {}) });
    });

    afterEach(() => {
        vi.restoreAllMocks();
        vi.unstubAllGlobals();
    });

    async function requestIsSent(client: AxiosInstance) {
        void client.put("/api/histories/history_id/publish");
        await new Promise((resolve) => setTimeout(resolve));
        return send.mock.calls.length > 0;
    }

    it("sends a request without waiting for a cookie read", async () => {
        const client = axios.create();
        disableXsrfCookieLookup(client);
        expect(await requestIsSent(client)).toBe(true);
    });

    // If this fails, axios no longer waits for the cookie and disableXsrfCookieLookup can go.
    it("is needed, because axios waits for the cookie read by default", async () => {
        expect(await requestIsSent(axios.create())).toBe(false);
    });
});
