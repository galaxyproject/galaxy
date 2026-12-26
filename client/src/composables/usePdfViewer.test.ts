import flushPromises from "flush-promises";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { type EffectScope, effectScope, type Ref, ref } from "vue";

import { fetchPlugin } from "@/api/plugins";

import { usePdfViewer } from "./usePdfViewer";

const isTouchDevice = ref(true);

vi.mock("@vueuse/core", () => ({
    useMediaQuery: () => isTouchDevice,
}));

vi.mock("@/api/plugins", () => ({
    fetchPlugin: vi.fn(),
}));

const mockedFetchPlugin = vi.mocked(fetchPlugin);

let scope: EffectScope;

/** Runs the composable in a scope that ends with the test, as a component would. */
function setup(isPdf: Ref<boolean>) {
    return scope.run(() => usePdfViewer(isPdf))!;
}

describe("usePdfViewer", () => {
    beforeEach(() => {
        scope = effectScope();
        isTouchDevice.value = true;
        mockedFetchPlugin.mockReset();
        mockedFetchPlugin.mockResolvedValue({ name: "pdf", description: "", href: "", html: "" });
    });

    afterEach(() => scope.stop());

    it("leaves a PDF to the browser where a mouse is the main input", async () => {
        isTouchDevice.value = false;
        const { pdfViewer, pdfViewerPending } = setup(ref(true));
        await flushPromises();
        expect(pdfViewer.value).toBeNull();
        expect(pdfViewerPending.value).toBe(false);
        expect(mockedFetchPlugin).not.toHaveBeenCalled();
    });

    it("leaves other datasets alone on a touch device", async () => {
        const { pdfViewer, pdfViewerPending } = setup(ref(false));
        await flushPromises();
        expect(pdfViewer.value).toBeNull();
        expect(pdfViewerPending.value).toBe(false);
        expect(mockedFetchPlugin).not.toHaveBeenCalled();
    });

    it("shows a PDF with the PDF viewer on a touch device", async () => {
        const { pdfViewer, pdfViewerPending } = setup(ref(true));
        expect(pdfViewer.value).toBeNull();
        expect(pdfViewerPending.value).toBe(true);
        await flushPromises();
        expect(mockedFetchPlugin).toHaveBeenCalledWith("pdf");
        expect(pdfViewer.value).toBe("pdf");
        expect(pdfViewerPending.value).toBe(false);
    });

    it("falls back to the browser where the PDF viewer is not installed", async () => {
        mockedFetchPlugin.mockRejectedValue(new Error("Not found"));
        const { pdfViewer, pdfViewerPending } = setup(ref(true));
        await flushPromises();
        expect(pdfViewer.value).toBeNull();
        expect(pdfViewerPending.value).toBe(false);
    });

    it("looks for the PDF viewer once a PDF is on display", async () => {
        const isPdf = ref(false);
        const { pdfViewer } = setup(isPdf);
        isPdf.value = true;
        await flushPromises();
        expect(pdfViewer.value).toBe("pdf");
    });
});
