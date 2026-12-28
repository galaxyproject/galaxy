import { describe, expect, it } from "vitest";

import { rawToTable } from "./tables";

const TEXT = "\nURI\tName\nhttps://example.org/a\ta\n\n \t\nhttps://example.org/b\tb\n";
const HEADER = ["URI", "Name"];
const ROW_A = ["https://example.org/a", "a"];
const ROW_B = ["https://example.org/b", "b"];

describe("rawToTable", () => {
    it("leaves blank lines out", () => {
        expect(rawToTable(TEXT)).toEqual([HEADER, ROW_A, ROW_B]);
    });

    it.each(["\n", "\r\n", "\r"])(
        "keeps blank lines below the first row as empty rows with %j line ends",
        (lineEnd) => {
            const table = rawToTable(TEXT.replaceAll("\n", lineEnd), { keepBlankLines: true });
            expect(table).toEqual([HEADER, ROW_A, [], [], ROW_B, []]);
        },
    );

    it("has no rows for text holding only blank lines", () => {
        expect(rawToTable("\n  \n", { keepBlankLines: true })).toEqual([]);
    });
});
