import type { UploadOptionKey } from "@/composables/upload/uploadOptionModel";

/** Test id stem of each upload option: a row's checkbox appends "-toggle", the table header's "-toggle-all". */
export const uploadOptionTestIds: Record<UploadOptionKey, string> = {
    spaceToTab: "space-to-tab",
    toPosixLines: "to-posix-lines",
    deferred: "deferred",
    autoDecompress: "auto-decompress",
};
