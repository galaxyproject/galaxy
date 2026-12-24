import flushPromises from "flush-promises";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ref } from "vue";

import { usePanelState } from "./usePanelState";

const isCompact = ref(false);
/** What local storage holds for the user */
const remembered = ref("tools");

vi.mock("@/composables/useCompactViewport", () => ({
    useCompactViewport: () => ({ isCompact }),
}));

vi.mock("@/composables/userLocalStorage", () => ({
    useUserLocalStorage: () => remembered,
}));

describe("usePanelState", () => {
    beforeEach(() => {
        isCompact.value = false;
        remembered.value = "tools";
    });

    it("remembers the panel of a wide viewport", () => {
        const panel = usePanelState<string>("side-bar", "tools", "closed");
        expect(panel.value).toBe("tools");

        panel.value = "upload";
        expect(remembered.value).toBe("upload");
    });

    it("starts out closed on a compact viewport, whatever is remembered", () => {
        isCompact.value = true;

        const panel = usePanelState<string>("side-bar", "tools", "closed");
        expect(panel.value).toBe("closed");
    });

    it("leaves the remembered panel alone on a compact viewport", async () => {
        const panel = usePanelState<string>("side-bar", "tools", "closed");
        panel.value = "upload";

        isCompact.value = true;
        await flushPromises();
        expect(panel.value).toBe("closed");
        panel.value = "tools";
        expect(panel.value).toBe("tools");
        panel.value = "closed";
        expect(remembered.value).toBe("upload");

        isCompact.value = false;
        expect(panel.value).toBe("upload");
    });

    it("starts out closed again each time the viewport gets compact", async () => {
        const panel = usePanelState<string>("side-bar", "tools", "closed");

        isCompact.value = true;
        await flushPromises();
        panel.value = "tools";
        isCompact.value = false;
        await flushPromises();
        isCompact.value = true;
        await flushPromises();
        expect(panel.value).toBe("closed");
    });
});
