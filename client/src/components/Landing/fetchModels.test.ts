/*
 * All the types around the fetch API are broken because of:
 * https://github.com/galaxyproject/galaxy/issues/20227 so this file
 * does a lot of broken type casting to get the tests to run on actual
 * valid data that doesn't match the stated typescript types.
 */
import { describe, expect, it } from "vitest";

import type { AnyFetchTarget, NestedElementItem, UrlDataElement } from "@/api/tools";

import type { ParsedFetchWorkbookColumnType } from "../Collections/wizard/types";
import {
    DerivedColumn,
    type FetchTable,
    fetchTargetToRows,
    fetchTargetToTable,
    type RowType,
    tableToRequest,
} from "./fetchModels";

describe("fetchModels", () => {
    const urlDataElement: UrlDataElement = {
        src: "url",
        name: "file1.txt",
        url: "http://example.com/file1.txt",
        MD5: "md5hash",
        dbkey: "?",
        "SHA-1": "sha1hash",
        "SHA-256": "sha256hash",
        "SHA-512": "sha512hash",
        ext: "txt",
        tags: ["name:file1", "group:treatment:control", "foobar"],
    } as unknown as UrlDataElement;

    function expectRowToHaveColumnValue(
        table: FetchTable,
        rowIndex: number,
        columnType: ParsedFetchWorkbookColumnType,
        expectedValue: any,
    ) {
        const columnKey = new DerivedColumn(columnType, 0, "").key();
        const row = table.rows[rowIndex] as RowType;
        expect(row).toBeDefined();
        expect(row[columnKey]).toEqual(expectedValue);
    }

    const simpleTarget: AnyFetchTarget = {
        destination: { type: "hdas" },
        elements: [urlDataElement],
        auto_decompress: false,
    };

    it("fetchTargetToTable returns correct columns and rows for simple target", () => {
        const table = fetchTargetToTable(simpleTarget);
        const columnTypes = table.columns.map((c) => c.type);
        expect(columnTypes).toEqual(
            expect.arrayContaining([
                "name",
                "url",
                "hash_md5",
                "hash_sha1",
                "hash_sha256",
                "hash_sha512",
                "file_type",
                "dbkey",
                "name_tag",
                "group_tags",
                "tags",
            ]),
        );
        expectRowToHaveColumnValue(table, 0, "name", "file1.txt");
        expectRowToHaveColumnValue(table, 0, "url", "http://example.com/file1.txt");
        expectRowToHaveColumnValue(table, 0, "hash_md5", "md5hash");
        expectRowToHaveColumnValue(table, 0, "hash_sha1", "sha1hash");
        expectRowToHaveColumnValue(table, 0, "hash_sha256", "sha256hash");
        expectRowToHaveColumnValue(table, 0, "hash_sha512", "sha512hash");
        expectRowToHaveColumnValue(table, 0, "file_type", "txt");
        expectRowToHaveColumnValue(table, 0, "dbkey", "?");
        expectRowToHaveColumnValue(table, 0, "name_tag", "file1");
        expectRowToHaveColumnValue(table, 0, "group_tags", "treatment:control");
        expectRowToHaveColumnValue(table, 0, "tags", "foobar");
    });

    it("fetchTargetToRows handles missing optional fields", () => {
        const partialElement: UrlDataElement = {
            src: "url",
            name: "file2.txt",
            url: "http://example.com/file2.txt",
        } as UrlDataElement;
        const columns: DerivedColumn[] = [
            new DerivedColumn("name", 0, "Name"),
            new DerivedColumn("url", 0, "URL"),
            new DerivedColumn("hash_md5", 0, "MD5"),
        ];
        const rows = fetchTargetToRows(
            { collection_type: null, elements: [partialElement] } as AnyFetchTarget,
            columns,
            [],
        );
        expect(rows[0]!["name"]).toEqual("file2.txt");
        expect(rows[0]!["url"]).toEqual("http://example.com/file2.txt");
        expect(rows[0]!["hash_md5"]).toEqual(null);
    });

    it("fetchTargetToTable handles collection_type list", () => {
        const partialElement: UrlDataElement = {
            src: "url",
            name: "A",
            url: "http://example.com/file2.txt",
        } as UrlDataElement;
        const target: AnyFetchTarget = {
            destination: { type: "hdas" },
            collection_type: "list",
            elements: [partialElement],
            auto_decompress: false,
        };
        const table = fetchTargetToTable(target);
        const listIdentifierColKey = "list_identifiers";
        // Should include the identifier value in rows
        const identifierRow = table.rows.find((row) => row[listIdentifierColKey] === "A");
        expect(identifierRow).toBeDefined();
    });

    it("fetchTargetToTable throws on unsupported collection_type", () => {
        const target: AnyFetchTarget = {
            collection_type: "foo",
            elements: [],
            destination: { type: "hdas" },
            auto_decompress: false,
        };
        expect(() => fetchTargetToTable(target)).toThrow(/Unsupported collection type part/);
    });

    it("fetchTargetToRows throws if url is missing", () => {
        const badElement: UrlDataElement = {
            src: "url",
            name: "badfile",
            // url missing
        } as any;
        const columns: DerivedColumn[] = [new DerivedColumn("url", 0, "URL")];
        expect(() =>
            fetchTargetToRows({ collection_type: null, elements: [badElement] } as AnyFetchTarget, columns, []),
        ).toThrow(/URL is required/);
    });

    it("fetchTargetToTable handles nested paired collection", () => {
        const forwardElement: UrlDataElement = {
            src: "url",
            name: "forward",
            url: "http://example.com/sample1-forward1.txt",
        } as UrlDataElement;
        const reverseElement: UrlDataElement = {
            src: "url",
            name: "reverse",
            url: "http://example.com/sample1-reverse1.txt",
        } as UrlDataElement;

        const target: AnyFetchTarget = {
            collection_type: "list:paired",
            elements: [
                {
                    name: "sample1",
                    elements: [forwardElement, reverseElement],
                } as NestedElementItem,
            ],
            destination: { type: "hdca" },
            auto_decompress: false,
        };
        const table = fetchTargetToTable(target);
        // Should include left/right in rows
        expect(table.rows.some((row) => row["paired_identifier"] === "forward")).toBe(true);
        expect(table.rows.some((row) => row["paired_identifier"] === "reverse")).toBe(true);
    });

    describe("tableToRequest", () => {
        const simplestUrlElement: UrlDataElement = {
            src: "url",
            url: "http://example.com/file1.txt",
        } as unknown as UrlDataElement;

        const elementWithTabToSpace: UrlDataElement = {
            src: "url",
            url: "http://example.com/file2.txt",
            space_to_tab: true,
        } as unknown as UrlDataElement;

        const simplestTarget: AnyFetchTarget = {
            destination: { type: "hdas" },
            elements: [simplestUrlElement],
            auto_decompress: false,
        };

        const targetWithDecompressOn: AnyFetchTarget = {
            destination: { type: "hdas" },
            elements: [simplestUrlElement],
            auto_decompress: true,
        };

        const targetWithNoDecompressSpecified: AnyFetchTarget = {
            destination: { type: "hdas" },
            elements: [simplestUrlElement],
        } as unknown as AnyFetchTarget;

        const targetWithTabToSpaceElement: AnyFetchTarget = {
            destination: { type: "hdas" },
            elements: [elementWithTabToSpace],
            auto_decompress: false,
        };

        const namedListWithDeferredElements: AnyFetchTarget = {
            destination: { type: "hdca" },
            collection_type: "list",
            name: "ANVIL_T2T_CHRY",
            elements: [
                {
                    src: "url",
                    name: "big.bam",
                    url: "https://example.com/big.bam",
                    MD5: "md5hash",
                    info: "drs://example/big",
                    deferred: true,
                },
                {
                    src: "url",
                    name: "small.bed",
                    url: "https://example.com/small.bed",
                    MD5: "md5hash2",
                    info: "drs://example/small",
                    deferred: false,
                },
            ],
            auto_decompress: false,
        } as unknown as AnyFetchTarget;

        it("keeps deferred, info and the collection name", () => {
            const table = fetchTargetToTable(namedListWithDeferredElements);
            expect(table.columns.map((c) => c.type)).toEqual(expect.arrayContaining(["deferred", "info"]));
            expectRowToHaveColumnValue(table, 0, "deferred", true);
            expectRowToHaveColumnValue(table, 1, "deferred", false);
            expectRowToHaveColumnValue(table, 0, "info", "drs://example/big");
            const restored = tableToRequest(table) as any;
            expect(restored.name).toEqual("ANVIL_T2T_CHRY");
            expect(restored.elements.map((e: any) => e.deferred)).toEqual([true, false]);
            expect(restored.elements[1].info).toEqual("drs://example/small");
        });

        it("reads hashes stored as a list, as a claimed landing has them", () => {
            const target = {
                destination: { type: "hdas" },
                elements: [
                    {
                        src: "url",
                        url: "https://example.com/a.bed",
                        hashes: [
                            { hash_function: "MD5", hash_value: "md5hash" },
                            { hash_function: "SHA-1", hash_value: "sha1hash" },
                            { hash_function: "SHA-256", hash_value: "sha256hash" },
                            { hash_function: "SHA-512", hash_value: "sha512hash" },
                        ],
                    },
                ],
            } as unknown as AnyFetchTarget;
            const table = fetchTargetToTable(target);
            expectRowToHaveColumnValue(table, 0, "hash_md5", "md5hash");
            expectRowToHaveColumnValue(table, 0, "hash_sha1", "sha1hash");
            expectRowToHaveColumnValue(table, 0, "hash_sha256", "sha256hash");
            expectRowToHaveColumnValue(table, 0, "hash_sha512", "sha512hash");
            const restored = tableToRequest(table) as any;
            // Hashes go back as a hashes list, the form Galaxy stores and upload.ts sends.
            expect(restored.elements[0].hashes).toEqual([
                { hash_function: "MD5", hash_value: "md5hash" },
                { hash_function: "SHA-1", hash_value: "sha1hash" },
                { hash_function: "SHA-256", hash_value: "sha256hash" },
                { hash_function: "SHA-512", hash_value: "sha512hash" },
            ]);
            expect(restored.elements[0]).not.toHaveProperty("SHA-256");
        });

        const { MD5, "SHA-1": sha1, "SHA-256": sha256, "SHA-512": sha512, ...unhashedElement } = urlDataElement as any;
        const simpleTargetWithHashList = {
            ...simpleTarget,
            elements: [
                {
                    ...unhashedElement,
                    hashes: [
                        { hash_function: "MD5", hash_value: MD5 },
                        { hash_function: "SHA-1", hash_value: sha1 },
                        { hash_function: "SHA-256", hash_value: sha256 },
                        { hash_function: "SHA-512", hash_value: sha512 },
                    ],
                },
            ],
        } as AnyFetchTarget;

        const targetsForRoundTripCheck: AnyFetchTarget[] = [
            simplestTarget,
            simpleTargetWithHashList,
            targetWithDecompressOn,
            targetWithTabToSpaceElement,
            targetWithNoDecompressSpecified,
        ];

        it("should round trip any supported target", () => {
            targetsForRoundTripCheck.forEach((target) => {
                // Deep clone target and sort any 'tags' arrays for comparison
                // the order here is not guaranteed in the conversion - at least
                // between different kinds of tags (name, group, etc.)
                function sortTagsDeep(obj: any): any {
                    if (Array.isArray(obj)) {
                        return obj.map(sortTagsDeep);
                    } else if (obj && typeof obj === "object") {
                        const newObj: any = {};
                        for (const key of Object.keys(obj)) {
                            if (key === "tags" && Array.isArray(obj[key])) {
                                newObj[key] = [...obj[key]].sort();
                            } else {
                                newObj[key] = sortTagsDeep(obj[key]);
                            }
                        }
                        return newObj;
                    }
                    return obj;
                }
                const table = fetchTargetToTable(sortTagsDeep(target));
                const restoredTarget = tableToRequest(table);
                expect(sortTagsDeep(restoredTarget)).toEqual(sortTagsDeep(target));
            });
        });
    });

    it("rebuilds collection elements as url elements once the table is edited", () => {
        const target = {
            destination: { type: "hdca" },
            collection_type: "list",
            name: "beds",
            elements: [{ src: "url", name: "a.bed", url: "https://example.com/a.bed" }],
        } as unknown as AnyFetchTarget;

        const request = tableToRequest(fetchTargetToTable(target)) as any;

        // The fetch API tells element kinds apart by src; without it the import is refused.
        expect(request.elements[0]).toMatchObject({ src: "url", name: "a.bed", url: "https://example.com/a.bed" });
    });

    describe("nested collections after an edit", () => {
        function urlElement(name: string, extra: Record<string, unknown> = {}) {
            return { src: "url", name, url: `https://example.com/${name}`, ...extra };
        }

        function md5(hashValue: string) {
            return [{ hash_function: "MD5", hash_value: hashValue }];
        }

        it.each([
            [
                "list:paired",
                {
                    destination: { type: "hdca" },
                    collection_type: "list:paired",
                    name: "reads",
                    elements: [
                        {
                            name: "sample1",
                            elements: [
                                urlElement("forward", {
                                    hashes: md5("aa11"),
                                    deferred: true,
                                    info: "drs://example/aa11",
                                }),
                                urlElement("reverse", {
                                    hashes: md5("aa22"),
                                    deferred: true,
                                    info: "drs://example/aa22",
                                }),
                            ],
                        },
                        {
                            name: "sample2",
                            elements: [
                                urlElement("forward", { hashes: md5("bb11") }),
                                urlElement("reverse", { hashes: md5("bb22") }),
                            ],
                        },
                    ],
                },
            ],
            [
                "list:list",
                {
                    destination: { type: "hdca" },
                    collection_type: "list:list",
                    name: "runs",
                    elements: [
                        { name: "run1", elements: [urlElement("a.bed", { deferred: true }), urlElement("b.bed")] },
                        { name: "run2", elements: [urlElement("c.bed")] },
                    ],
                },
            ],
            [
                "list:paired_or_unpaired",
                {
                    destination: { type: "hdca" },
                    collection_type: "list:paired_or_unpaired",
                    name: "reads",
                    elements: [
                        { name: "sample1", elements: [urlElement("forward"), urlElement("reverse")] },
                        { name: "sample2", elements: [urlElement("unpaired", { deferred: true })] },
                    ],
                },
            ],
            [
                "list:paired without a name",
                {
                    destination: { type: "hdca" },
                    collection_type: "list:paired",
                    elements: [{ name: "sample1", elements: [urlElement("forward"), urlElement("reverse")] }],
                },
            ],
        ])("rebuilds a %s target as it was", (_description, target) => {
            const restored = tableToRequest(fetchTargetToTable(target as unknown as AnyFetchTarget));

            expect(restored).toMatchObject(target);
        });
    });

    describe("collections the rebuild can't reproduce", () => {
        function listTarget(elements: unknown[], collectionType = "list"): AnyFetchTarget {
            return {
                destination: { type: "hdca" },
                collection_type: collectionType,
                name: "beds",
                elements,
            } as unknown as AnyFetchTarget;
        }

        // The rebuild finds elements by identifier, so these would be merged into one element on edit.
        it.each([
            [
                "unnamed elements",
                listTarget([
                    { src: "url", url: "https://example.com/a.bed" },
                    { src: "url", url: "https://example.com/b.bed" },
                ]),
            ],
            [
                "repeated identifiers",
                listTarget([
                    { src: "url", name: "a.bed", url: "https://example.com/a.bed" },
                    { src: "url", name: "a.bed", url: "https://example.com/b.bed" },
                ]),
            ],
            [
                "repeated inner identifiers",
                listTarget(
                    [
                        {
                            name: "run1",
                            elements: [
                                { src: "url", name: "a.bed", url: "https://example.com/a.bed" },
                                { src: "url", name: "a.bed", url: "https://example.com/b.bed" },
                            ],
                        },
                    ],
                    "list:list",
                ),
            ],
        ])("leaves a collection with %s to the raw request view", (_, target) => {
            expect(() => fetchTargetToTable(target)).toThrow(/not uniquely named/);
        });

        // The table shows only URL elements, so anything else would be hidden, then dropped on edit.
        it.each([
            [
                "a pasted element",
                listTarget([
                    { src: "url", name: "a.bed", url: "https://example.com/a.bed" },
                    { src: "pasted", name: "b.bed", paste_content: "chr1\t1\t2" },
                ]),
            ],
            [
                "a nested element from a server path",
                listTarget(
                    [{ name: "run1", elements: [{ src: "path", name: "a.bed", path: "/data/a.bed" }] }],
                    "list:list",
                ),
            ],
        ])("leaves a collection with %s to the raw request view", (_, target) => {
            expect(() => fetchTargetToTable(target)).toThrow(/elements the table can't show/);
        });

        it("leaves a collection target without a collection type to the raw request view", () => {
            const target = { ...listTarget([{ src: "url", name: "a", url: "https://e/a" }]), collection_type: null };
            expect(() => fetchTargetToTable(target as unknown as AnyFetchTarget)).toThrow(/without a collection type/);
        });

        // The rebuild writes only the fields the table has columns for.
        it.each([
            [
                "URL headers",
                listTarget([
                    {
                        src: "url",
                        name: "a.bam",
                        url: "https://example.com/a.bam",
                        headers: { Authorization: "Bearer x" },
                    },
                ]),
            ],
            [
                "a created_from_basename",
                listTarget([
                    { src: "url", name: "a.bam", url: "https://example.com/a.zip", created_from_basename: "a.zip" },
                ]),
            ],
            [
                "tags on a nested element",
                listTarget(
                    [{ name: "run1", tags: ["group:run1"], elements: [{ src: "url", name: "a", url: "https://e/a" }] }],
                    "list:list",
                ),
            ],
        ])("leaves a collection with %s to the raw request view", (_, target) => {
            expect(() => fetchTargetToTable(target)).toThrow(/fields the table can't show/);
        });

        it("still shows a collection whose unmodeled fields are empty, as a file landing's are", () => {
            const target = {
                ...listTarget([
                    {
                        src: "url",
                        name: "a.bam",
                        url: "https://example.com/a.bam",
                        ext: "bam",
                        dbkey: "?",
                        info: null,
                        tags: null,
                        created_from_basename: null,
                        hashes: [],
                    },
                ]),
                column_definitions: null,
                rows: null,
            } as unknown as AnyFetchTarget;

            expect(fetchTargetToTable(target).rows).toHaveLength(1);
        });
    });

    describe("sample sheets", () => {
        function sheetTarget(): AnyFetchTarget {
            return {
                destination: { type: "hdca" },
                collection_type: "sample_sheet",
                name: "ENCORE",
                tags: ["name:phs003018"],
                column_definitions: [
                    { name: "drs_uri", type: "string", optional: true },
                    { name: "replicate", type: "int", optional: true },
                    { name: "control", type: "boolean", optional: true },
                    // A column named like one of the table's own fields must not touch that field.
                    { name: "info", type: "string", optional: true },
                ],
                rows: {
                    "a.bam": ["drs://drs.anv0:v2_aa", 1, true, "from the sheet"],
                    "b.bam": [null, 2, false, null],
                },
                elements: [
                    { src: "url", name: "a.bam", url: "https://example.com/a.bam", deferred: true },
                    { src: "url", name: "b.bam", url: "https://example.com/b.bam", info: "element info" },
                ],
            } as unknown as AnyFetchTarget;
        }

        it("shows a flat sample sheet as a table with its columns", () => {
            const table = fetchTargetToTable(sheetTarget());

            expect(table.columns.map((column) => column.key())).toContain("list_identifiers");
            expect(table.sampleSheetColumns?.map((column) => column.name)).toEqual([
                "drs_uri",
                "replicate",
                "control",
                "info",
            ]);
            expect(table.rows[0]).toMatchObject({
                list_identifiers: "a.bam",
                sample_sheet_column_0: "drs://drs.anv0:v2_aa",
                sample_sheet_column_1: 1,
                sample_sheet_column_2: true,
                sample_sheet_column_3: "from the sheet",
            });
            expect(table.rows[1]).toMatchObject({ info: "element info", sample_sheet_column_0: null });
        });

        it("rebuilds the sheet rows under the current identifiers, with their types", () => {
            const table = fetchTargetToTable(sheetTarget());
            table.rows[0]!["list_identifiers"] = "renamed.bam";

            const request = tableToRequest(table) as any;

            expect(request.collection_type).toEqual("sample_sheet");
            expect(request.column_definitions).toEqual((sheetTarget() as any).column_definitions);
            expect(request.rows).toBeUndefined();
            expect(request.elements.map((element: any) => [element.name, element.row])).toEqual([
                ["renamed.bam", ["drs://drs.anv0:v2_aa", 1, true, "from the sheet"]],
                ["b.bam", [null, 2, false, null]],
            ]);
            expect(request.elements[0].info).toBeFalsy();
            expect(request.elements[1].info).toEqual("element info");
            expect(request.elements[0].deferred).toBe(true);
        });

        it("keeps the row of an element named like a fetch request field", () => {
            const target = sheetTarget() as any;
            target.elements[1].name = "items";
            target.rows = { "a.bam": target.rows["a.bam"], items: target.rows["b.bam"] };

            const request = tableToRequest(fetchTargetToTable(target)) as any;

            expect(request.elements[1]).toMatchObject({ name: "items", row: [null, 2, false, null] });
        });

        it("leaves nested sample sheets to the raw request view", () => {
            const target = { ...sheetTarget(), collection_type: "sample_sheet:paired" } as AnyFetchTarget;
            expect(() => fetchTargetToTable(target)).toThrow(/Unsupported collection type part/);
        });

        it("reads an element's own row when the target has none for it", () => {
            const target = sheetTarget() as any;
            target.elements[1].row = target.rows["b.bam"];
            delete target.rows["b.bam"];

            const table = fetchTargetToTable(target);

            expect(table.rows[1]).toMatchObject({ sample_sheet_column_1: 2, sample_sheet_column_2: false });
            expect((tableToRequest(table) as any).elements[1].row).toEqual([null, 2, false, null]);
        });

        it("keeps the row of an element named like an Object property", () => {
            const target = sheetTarget() as any;
            target.elements[1].name = "constructor";
            target.elements[1].row = target.rows["b.bam"];
            delete target.rows["b.bam"];

            const table = fetchTargetToTable(target);

            expect((tableToRequest(table) as any).elements[1]).toMatchObject({
                name: "constructor",
                row: [null, 2, false, null],
            });
        });

        // Anything the table can't show would still be imported, so these show the raw request instead.
        it.each([
            [
                "a column referring to other elements",
                (t: any) => (t.column_definitions[0].type = "element_identifier"),
                /refer to other elements/,
            ],
            ["a missing row", (t: any) => delete t.rows["b.bam"], /missing or has the wrong number/],
            ["a row of the wrong length", (t: any) => t.rows["b.bam"].pop(), /missing or has the wrong number/],
            [
                "a row for an element the target doesn't have",
                (t: any) => (t.rows["c.bam"] = [null, 3, true, null]),
                /elements the target doesn't have/,
            ],
            [
                "duplicate element names",
                (t: any) => {
                    t.elements[1].name = "a.bam";
                    delete t.rows["b.bam"];
                },
                /A collection whose elements are not uniquely named/,
            ],
            [
                "an element that is not a URL",
                (t: any) => (t.elements[1] = { src: "pasted", name: "b.bam", paste_content: "x" }),
                /elements the table can't show/,
            ],
            ["no column definitions", (t: any) => delete t.column_definitions, /without column definitions/],
            ["sheet rows on a plain list", (t: any) => (t.collection_type = "list"), /not a sample sheet/],
        ])("leaves a sample sheet with %s to the raw request view", (_, change, message) => {
            const target = sheetTarget();
            change(target);
            expect(() => fetchTargetToTable(target)).toThrow(message);
        });
    });
});
