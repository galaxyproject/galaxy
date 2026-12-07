import { describe, expect, it } from "vitest";

import type { SampleSheetColumnDefinitions } from "@/api";

import { checkPastedHeader, sampleSheetPasteHeader, tableToBase64Tsv } from "./pastedSampleSheet";

const COLUMNS: SampleSheetColumnDefinitions = [
    { name: "Condition", type: "string", optional: false },
    { name: "Replicate", type: "int", optional: false },
];

const URI = "https://example.org/s1_R1.fastq.gz";

describe("sampleSheetPasteHeader", () => {
    it("follows the workbook template's columns", () => {
        expect(sampleSheetPasteHeader("sample_sheet:paired", COLUMNS)).toEqual([
            "URI 1 (forward)",
            "URI 2 (reverse)",
            "Element identifier",
            "Condition",
            "Replicate",
        ]);
        expect(sampleSheetPasteHeader("sample_sheet", COLUMNS)).toEqual([
            "URI",
            "Element identifier",
            "Condition",
            "Replicate",
        ]);
        expect(sampleSheetPasteHeader("sample_sheet:record", COLUMNS)).toBeUndefined();
    });
});

describe("checkPastedHeader", () => {
    it("treats a table starting with a URI as headerless", () => {
        expect(checkPastedHeader([[URI], [URI]], "sample_sheet", COLUMNS)).toEqual({ hasHeader: false });
        expect(checkPastedHeader([[URI, URI]], "sample_sheet:paired", COLUMNS)).toEqual({ hasHeader: false });
    });

    it("accepts the template header in any case and with freely worded URI titles", () => {
        const table = [
            ["forward", "reverse", "sample", "CONDITION", "replicate "],
            [URI, URI, "s1", "treated", "1"],
        ];
        expect(checkPastedHeader(table, "sample_sheet:paired", COLUMNS)).toEqual({
            hasHeader: true,
            error: undefined,
        });
    });

    it("allows extra columns after the sample sheet columns", () => {
        const table = [
            ["URI", "Element identifier", "Condition", "Replicate", "dbkey"],
            [URI, "s1", "treated", "1", "hg38"],
        ];
        expect(checkPastedHeader(table, "sample_sheet", COLUMNS)).toEqual({ hasHeader: true, error: undefined });
    });

    it("reports a header missing a URI column", () => {
        const table = [
            ["URI", "Element identifier", "Condition", "Replicate"],
            [URI, "s1", "treated", "1"],
        ];
        const check = checkPastedHeader(table, "sample_sheet:paired", COLUMNS);
        expect(check.hasHeader && check.error).toContain("expected at least 5");
    });

    it("reports sample sheet columns out of order", () => {
        const table = [
            ["URI", "Element identifier", "Replicate", "Condition"],
            [URI, "s1", "1", "treated"],
        ];
        const check = checkPastedHeader(table, "sample_sheet", COLUMNS);
        expect(check.hasHeader && check.error).toContain(
            'Column 3 of the header row is "Replicate", expected "Condition"',
        );
    });

    it("names the first cell when a table without a header starts with something other than a URI", () => {
        const table = [
            ["s1", URI, "treated", "1"],
            ["s2", URI, "control", "2"],
        ];
        const check = checkPastedHeader(table, "sample_sheet", COLUMNS);
        expect(check.hasHeader && check.error).toContain(
            'The first row is read as a header row because its first cell "s1" is not a URI.',
        );
    });

    it("reports a header without data rows", () => {
        const check = checkPastedHeader(
            [["URI", "Element identifier", "Condition", "Replicate"]],
            "sample_sheet",
            COLUMNS,
        );
        expect(check.hasHeader && check.error).toContain("no rows of data");
    });
});

describe("tableToBase64Tsv", () => {
    it("encodes rows as UTF-8 TSV", () => {
        const encoded = tableToBase64Tsv([
            ["URI", "Element identifier"],
            [URI, "échantillon"],
        ]);
        const decoded = new TextDecoder().decode(Uint8Array.from(atob(encoded), (c) => c.charCodeAt(0)));
        expect(decoded).toBe(`URI\tElement identifier\n${URI}\téchantillon`);
    });
});
