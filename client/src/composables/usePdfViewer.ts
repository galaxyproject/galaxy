import { useMediaQuery } from "@vueuse/core";
import { computed, type Ref, ref, watch } from "vue";

import { fetchPlugin } from "@/api/plugins";

/** The visualization plugin that draws PDF documents with PDF.js. */
const PDF_VIEWER = "pdf";

/** Phones and tablets: a touch screen is the main input and nothing hovers. */
const TOUCH_DEVICE_QUERY = "(hover: none) and (pointer: coarse)";

/**
 * Phones and tablets have no PDF viewer that works in a frame: iOS draws the first page at its own
 * size, cut off and without scrolling or zoom, and Android usually draws nothing. There the PDF
 * viewer plugin shows a PDF dataset instead, where it is installed.
 *
 * @param isPdf whether the dataset on display is a PDF
 * @returns `pdfViewer`, the plugin to show the dataset with or `null` for the frame of the browser,
 * and `pdfViewerPending`, true until that is known
 */
export function usePdfViewer(isPdf: Ref<boolean>) {
    const isTouchDevice = useMediaQuery(TOUCH_DEVICE_QUERY);
    const installed = ref<boolean | null>(null);

    const wanted = computed(() => isPdf.value && isTouchDevice.value);

    watch(
        wanted,
        async (isWanted) => {
            if (isWanted && installed.value === null) {
                try {
                    await fetchPlugin(PDF_VIEWER);
                    installed.value = true;
                } catch {
                    installed.value = false;
                }
            }
        },
        { immediate: true },
    );

    const pdfViewer = computed(() => (wanted.value && installed.value ? PDF_VIEWER : null));
    const pdfViewerPending = computed(() => wanted.value && installed.value === null);

    return { pdfViewer, pdfViewerPending };
}
