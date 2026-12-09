import type { SampleSheetColumnDefinitions } from "@/api";
import type { SampleSheetCollectionType } from "@/api/datasetCollections";

/**
 * Leading column titles of the downloadable sample sheet workbook, so a copied header matches a filled-in template.
 * Keep in step with `prefix_columns` in lib/galaxy/model/dataset_collections/types/sample_sheet_workbook.py.
 */
const WORKBOOK_PREFIX_TITLES: Partial<Record<SampleSheetCollectionType, string[]>> = {
    sample_sheet: ["URI", "Element identifier"],
    "sample_sheet:paired": ["URI 1 (forward)", "URI 2 (reverse)", "Element identifier"],
    "sample_sheet:paired_or_unpaired": [
        "URI 1 (forward if paired)",
        "URI 2 (optional - reverse if paired)",
        "Element identifier",
    ],
};

export function sampleSheetPasteHeader(
    collectionType: SampleSheetCollectionType,
    columnDefinitions: SampleSheetColumnDefinitions | undefined,
): string[] | undefined {
    const prefixTitles = WORKBOOK_PREFIX_TITLES[collectionType];
    if (!prefixTitles) {
        return undefined;
    }
    return [...prefixTitles, ...(columnDefinitions ?? []).map((column) => column.name)];
}

export type PastedHeaderCheck = { hasHeader: false } | { hasHeader: true; error: string | undefined };

/**
 * A pasted table has a header when its first cell is not a URI. The workbook parser maps
 * columns by position, so the header must have the workbook's columns in the workbook's
 * order: URI and identifier titles may be worded freely, sample sheet column names must match.
 */
export function checkPastedHeader(
    table: string[][],
    collectionType: SampleSheetCollectionType,
    columnDefinitions: SampleSheetColumnDefinitions | undefined,
): PastedHeaderCheck {
    const expected = sampleSheetPasteHeader(collectionType, columnDefinitions);
    const header = table[0];
    if (!expected || !header || (header[0] ?? "").includes("://")) {
        return { hasHeader: false };
    }
    const expectedText = expected.join(", ");
    const readAsHeader = `The first row is read as a header row because its first cell "${header[0] ?? ""}" is not a URI.`;
    if (header.length < expected.length) {
        return {
            hasHeader: true,
            error: `${readAsHeader} The header row has ${header.length} columns, expected at least ${expected.length}: ${expectedText}.`,
        };
    }
    const prefixCount = expected.length - (columnDefinitions?.length ?? 0);
    for (let index = prefixCount; index < expected.length; index++) {
        const found = (header[index] ?? "").trim();
        const wanted = expected[index] as string;
        if (found.toLowerCase() !== wanted.toLowerCase()) {
            return {
                hasHeader: true,
                error: `${readAsHeader} Column ${index + 1} of the header row is "${found}", expected "${wanted}". Columns must be in this order: ${expectedText}.`,
            };
        }
    }
    if (table.length < 2) {
        return { hasHeader: true, error: "The pasted table has a header row but no rows of data." };
    }
    return { hasHeader: true, error: undefined };
}

/** Encode a pasted table as base64 TSV for the sample sheet workbook parser. */
export function tableToBase64Tsv(table: string[][]): string {
    const tsv = table.map((row) => row.join("\t")).join("\n");
    let binary = "";
    for (const byte of new TextEncoder().encode(tsv)) {
        binary += String.fromCharCode(byte);
    }
    return btoa(binary);
}
