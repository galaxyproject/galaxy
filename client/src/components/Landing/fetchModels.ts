import type { SampleSheetColumnValueT } from "@/api/datasetCollections";
import type {
    AnyFetchTarget,
    FetchDatasetHash,
    HdasUploadTarget,
    HdcaUploadTarget,
    NestedElement,
    NestedElementItem,
    UrlDataElement,
} from "@/api/tools";
import type { ParsedFetchWorkbookColumn, ParsedFetchWorkbookColumnType } from "@/components/Collections/wizard/types";
import { MAPPING_TARGETS } from "@/components/RuleBuilder/rule-definitions";

// The fetch request's own column type. The schema has a second, separately generated one that
// TypeScript won't assign to it.
export type FetchSampleSheetColumn = NonNullable<HdcaUploadTarget["column_definitions"]>[number];

export type CellValueType = SampleSheetColumnValueT | null;
export type RowType = Record<string, CellValueType>;
export type RowsType = RowType[];

// specify the order of column types to ensure consistent ordering
// for the table in the UI.
const canonicalColumnTypeOrder: ParsedFetchWorkbookColumnType[] = [
    "url",
    "list_identifiers",
    "paired_identifier",
    "paired_or_unpaired_identifier",
    "name",
    "deferred",
    "file_type",
    "dbkey",
    "tags",
    "info",
    "hash_sha1",
    "hash_md5",
    "hash_sha256",
    "hash_sha512",
    "to_posix_lines",
    "space_to_tab",
    "auto_decompress",
];

export class DerivedColumn implements ParsedFetchWorkbookColumn {
    type: ParsedFetchWorkbookColumnType;
    type_index: number;
    title: string;

    constructor(type: ParsedFetchWorkbookColumnType, typeIndex: number, title: string) {
        this.type = type;
        this.type_index = typeIndex;
        this.title = title;
    }

    key(): string {
        if (this.type_index > 0) {
            return `${this.type}_${this.type_index}`;
        } else {
            return this.type;
        }
    }
}

export interface FetchTable {
    columns: DerivedColumn[];
    rows: RowsType;
    isCollection: boolean;
    collectionType?: string;
    collectionName?: string;
    autoDecompress?: boolean;
    sampleSheetColumns?: FetchSampleSheetColumn[];
}

// Sample sheet columns are named by whoever built the request, so their row keys get a prefix
// that no derived column uses (and no dot, which the grid would read as a nested field).
export function sampleSheetColumnKey(index: number): string {
    return `sample_sheet_column_${index}`;
}

function sampleSheetColumnKeys(columnDefinitions: FetchSampleSheetColumn[]): string[] {
    return columnDefinitions.map((_, index) => sampleSheetColumnKey(index));
}

// A flat sample sheet is laid out like a list, one row per element. Nested sample sheets are
// left unsupported, so they fall back to the raw request view.
function collectionTypeParts(collectionType: string): string[] {
    return collectionType === "sample_sheet" ? ["list"] : collectionType.split(":");
}

function collectionTypeToColumns(collectionType: string | null | undefined): DerivedColumn[] {
    const columns: DerivedColumn[] = [];
    let listIdentifierCount = 0;
    // just make sure we're creating a simple type - don't let multiple paired or unpaired identifiers appear
    let pairedIdentifierCount = 0;
    if (collectionType) {
        const parts = collectionTypeParts(collectionType);
        let ranksOfTypeList = 0;
        for (const collectionTypePart of parts) {
            if (collectionTypePart === "list") {
                ranksOfTypeList++;
            }
        }
        for (const collectionTypePart of parts) {
            if (collectionTypePart === "list") {
                let title = "List Identifier";
                if (ranksOfTypeList == 2) {
                    if (listIdentifierCount === 0) {
                        title = "Outer List Identifier";
                    } else if (listIdentifierCount === 1) {
                        title = "Inner List Identifier";
                    }
                } else if (ranksOfTypeList > 2) {
                    title = `List Identifier ${listIdentifierCount + 1}`;
                }
                const column = new DerivedColumn("list_identifiers", listIdentifierCount, title);
                listIdentifierCount++;
                columns.push(column);
            } else if (collectionTypePart === "paired" && pairedIdentifierCount === 0) {
                const column = new DerivedColumn("paired_identifier", 0, "Paired Identifier");
                pairedIdentifierCount++;
                columns.push(column);
            } else if (collectionTypePart === "paired_or_unpaired" && pairedIdentifierCount === 0) {
                const column = new DerivedColumn("paired_or_unpaired_identifier", 0, "Paired / Unpaired Identifier");
                pairedIdentifierCount++;
                columns.push(column);
            } else {
                throw Error(`Unsupported collection type part encountered: ${collectionTypePart}. `);
            }
        }
    }
    return columns;
}

type HashFunctionName = FetchDatasetHash["hash_function"];

// Galaxy stores a landing's hashes as a list, so a claimed landing has `hashes` where the
// request that created it may have had `MD5`; read both.
function elementHash(item: UrlDataElement, hashFunction: HashFunctionName): string | null {
    return item[hashFunction] || item.hashes?.find((hash) => hash.hash_function === hashFunction)?.hash_value || null;
}

function fetchTargetToTableColumns(
    target: AnyFetchTarget | NestedElementItem,
    isCollection: boolean = false,
): DerivedColumn[] {
    const columns: DerivedColumn[] = [];

    function addColumnIfNew(column: DerivedColumn) {
        if (!columns.some((c) => c.type === column.type && c.type_index === column.type_index)) {
            columns.push(column);
        }
    }

    function toColumn(type: ParsedFetchWorkbookColumnType, typeIndex: number = 0): DerivedColumn {
        const titleBase = MAPPING_TARGETS[type].columnHeader || MAPPING_TARGETS[type].label || type;
        let title;
        if (typeIndex > 0) {
            title = `${titleBase} ${typeIndex + 1}`;
        } else {
            title = titleBase;
        }
        return new DerivedColumn(type, typeIndex, title);
    }

    function addDataElementColumn(item: UrlDataElement) {
        if (item.name && !isCollection) {
            addColumnIfNew(toColumn("name"));
        }
        if (elementHash(item, "MD5")) {
            addColumnIfNew(toColumn("hash_md5"));
        }
        if (elementHash(item, "SHA-1")) {
            addColumnIfNew(toColumn("hash_sha1"));
        }
        if (elementHash(item, "SHA-256")) {
            addColumnIfNew(toColumn("hash_sha256"));
        }
        if (elementHash(item, "SHA-512")) {
            addColumnIfNew(toColumn("hash_sha512"));
        }
        if (item.url) {
            addColumnIfNew(toColumn("url"));
        }
        if (item.deferred) {
            addColumnIfNew(toColumn("deferred"));
        }
        if (item.info) {
            addColumnIfNew(toColumn("info"));
        }
        if (item.ext) {
            addColumnIfNew(toColumn("file_type"));
        }
        if (item.dbkey) {
            addColumnIfNew(toColumn("dbkey"));
        }
        if (item.to_posix_lines) {
            addColumnIfNew(toColumn("to_posix_lines"));
        }
        if (item.space_to_tab) {
            addColumnIfNew(toColumn("space_to_tab"));
        }
        if (item.auto_decompress) {
            addColumnIfNew(toColumn("auto_decompress"));
        }
        if (item.tags && item.tags.length > 0) {
            let nameTagCount = 0;
            let groupTagCount = 0;
            let otherTagCount = 0;
            for (const tag of item.tags) {
                if (tag.startsWith("name:")) {
                    const nameTag = tag.substring(5);
                    if (nameTag) {
                        addColumnIfNew(toColumn("name_tag", nameTagCount++));
                    }
                } else if (tag.startsWith("group:")) {
                    const groupTag = tag.substring(6);
                    if (groupTag) {
                        addColumnIfNew(toColumn("group_tags", groupTagCount++));
                    }
                } else {
                    addColumnIfNew(toColumn("tags", otherTagCount++));
                }
            }
        }
    }

    if ("collection_type" in target && target.collection_type) {
        collectionTypeToColumns(target.collection_type).forEach((column) => {
            addColumnIfNew(column);
        });
    }
    if (!("elements" in target)) {
        throw Error("Unhandled fetch target type encountered.");
    } else {
        target.elements.forEach((value) => {
            const item = value as SupportedElementType;
            if ("src" in item && item.src === "url") {
                addDataElementColumn(item);
            } else if ("elements" in item) {
                const nestedItem: NestedElement = item;
                for (const column of fetchTargetToTableColumns(nestedItem, isCollection)) {
                    addColumnIfNew(column);
                }
            }
        });
    }

    // Sort columns by type, then by type_index
    columns.sort((a, b) => {
        let indexA = canonicalColumnTypeOrder.indexOf(a.type);
        let indexB = canonicalColumnTypeOrder.indexOf(b.type);
        if (indexA === -1) {
            indexA = 100;
        }
        if (indexB === -1) {
            indexB = 100;
        }

        if (indexA < indexB) {
            return -1;
        }
        if (indexA > indexB) {
            return 1;
        }
        return a.type_index - b.type_index;
    });
    return columns;
}

export function fetchTargetToRows(
    target: AnyFetchTarget | NestedElementItem,
    columns: DerivedColumn[],
    parentIdentifiers: string[],
): RowsType {
    const rows: RowsType = [];
    function addDataElementRow(item: UrlDataElement) {
        const row: RowType = {};
        for (const column of columns) {
            if (column.type == "list_identifiers") {
                row[column.key()] = parentIdentifiers[column.type_index] ?? item.name?.toString() ?? "";
            } else if (column.type === "paired_identifier") {
                row[column.key()] = item.name?.toString() ?? "";
            } else if (column.type === "paired_or_unpaired_identifier") {
                row[column.key()] = item.name?.toString() ?? "";
            } else if (column.type === "name") {
                if (item.name) {
                    row[column.key()] = item.name.toString();
                } else {
                    row[column.key()] = null;
                }
            } else if (column.type === "url") {
                if (item.url) {
                    row[column.key()] = item.url;
                } else {
                    throw Error("URL is required for data elements.");
                }
            } else if (column.type === "hash_md5") {
                row[column.key()] = elementHash(item, "MD5");
            } else if (column.type === "hash_sha1") {
                row[column.key()] = elementHash(item, "SHA-1");
            } else if (column.type === "hash_sha256") {
                row[column.key()] = elementHash(item, "SHA-256");
            } else if (column.type === "hash_sha512") {
                row[column.key()] = elementHash(item, "SHA-512");
            } else if (column.type === "file_type") {
                if (item.ext) {
                    row[column.key()] = item.ext;
                } else {
                    row[column.key()] = null;
                }
            } else if (column.type === "dbkey") {
                if (item.dbkey) {
                    row[column.key()] = item.dbkey;
                } else {
                    row[column.key()] = "?";
                }
            } else if (column.type === "deferred") {
                row[column.key()] = item.deferred ? true : false;
            } else if (column.type === "info") {
                row[column.key()] = item.info ?? null;
            } else if (column.type === "to_posix_lines") {
                row[column.key()] = item.to_posix_lines ? true : false;
            } else if (column.type === "space_to_tab") {
                row[column.key()] = item.space_to_tab ? true : false;
            } else if (column.type === "auto_decompress") {
                row[column.key()] = item.auto_decompress ? true : false;
            } else if (column.type === "name_tag") {
                if (item.tags && item.tags.length > 0) {
                    const nameTags = item.tags.filter((tag) => tag.startsWith("name:"));
                    if (nameTags.length > column.type_index) {
                        row[column.key()] = nameTags[column.type_index]!.substring(5);
                    } else {
                        row[column.key()] = null;
                    }
                } else {
                    row[column.key()] = null;
                }
            } else if (column.type === "group_tags") {
                if (item.tags && item.tags.length > 0) {
                    const groupTags = item.tags.filter((tag) => tag.startsWith("group:"));
                    if (groupTags.length > column.type_index) {
                        row[column.key()] = groupTags[column.type_index]!.substring(6);
                    } else {
                        row[column.key()] = null;
                    }
                } else {
                    row[column.key()] = null;
                }
            } else if (column.type === "tags") {
                if (item.tags && item.tags.length > 0) {
                    const genericTags = item.tags.filter(
                        (tag) => !tag.startsWith("group:") && !tag.startsWith("name:"),
                    );
                    if (genericTags.length > column.type_index) {
                        row[column.key()] = genericTags[column.type_index]!;
                    } else {
                        row[column.key()] = null;
                    }
                } else {
                    row[column.key()] = null;
                }
            }
        }
        rows.push(row);
    }

    if (!("elements" in target)) {
        throw Error("Unhandled fetch target type encountered.");
    } else {
        target.elements.forEach((value) => {
            const item = value as SupportedElementType;
            if ("src" in item && item.src === "url") {
                addDataElementRow(item);
            } else if ("elements" in item) {
                const newParentIdentifiers = [...parentIdentifiers, item.name?.toString() ?? ""];
                fetchTargetToRows(item, columns, newParentIdentifiers).forEach((row) => {
                    rows.push(row);
                });
            }
        });
    }
    return rows;
}

export function fetchTargetToTable(target: AnyFetchTarget): FetchTable {
    const isCollection = "collection_type" in target;
    const collectionType: string | undefined = isCollection ? target.collection_type || undefined : undefined;
    if (target.destination.type === "hdca" && !collectionType) {
        throw Error("A collection target without a collection type.");
    }
    const columns = fetchTargetToTableColumns(target, isCollection);
    if (isCollection && "elements" in target) {
        checkCollectionElements(target.elements as SupportedElementType[]);
    }
    const rows: RowsType = fetchTargetToRows(target, columns, []);
    const collectionName = isCollection && "name" in target && target.name ? String(target.name) : undefined;
    const table: FetchTable = {
        columns,
        rows,
        isCollection,
        collectionType,
        collectionName,
        autoDecompress: target.auto_decompress,
    };
    const sheet = sampleSheetOf(target);
    if (sheet) {
        const keys = sampleSheetColumnKeys(sheet.columnDefinitions);
        table.sampleSheetColumns = sheet.columnDefinitions;
        rows.forEach((row, rowIndex) => {
            const values = sheet.rowsByName.get(String(cellValue(table, rowIndex, "list_identifiers")))!;
            keys.forEach((key, index) => {
                row[key] = values[index] ?? null;
            });
        });
    }
    return table;
}

// The element fields the rebuild writes back; anything else set on an element would be dropped on edit.
// A nested element's collection_type is dropped too, but the fetch API only reads the target's.
const URL_ELEMENT_TABLE_FIELDS = new Set([
    "src",
    "url",
    "name",
    "ext",
    "dbkey",
    "info",
    "deferred",
    "tags",
    "space_to_tab",
    "to_posix_lines",
    "auto_decompress",
    "MD5",
    "SHA-1",
    "SHA-256",
    "SHA-512",
    "hashes",
    "row",
]);
const NESTED_ELEMENT_TABLE_FIELDS = new Set(["name", "elements", "collection_type"]);

function hasFieldOutside(element: SupportedElementType, fields: Set<string>): boolean {
    return Object.entries(element).some(([key, value]) => value !== null && value !== undefined && !fields.has(key));
}

/**
 * Throws -- which shows the raw request instead of the table -- for a collection the rebuild after
 * an edit would change. It finds elements by identifier, so unnamed or repeated ones would merge, and
 * it rebuilds only the URL elements and fields the table shows.
 */
function checkCollectionElements(elements: SupportedElementType[]) {
    const names = new Set<string>();
    for (const element of elements) {
        const name = element.name?.toString();
        if (!name || names.has(name)) {
            throw Error("A collection whose elements are not uniquely named.");
        }
        names.add(name);
        const isNested = "elements" in element;
        if (!isNested && (!("src" in element) || element.src !== "url")) {
            throw Error("A collection with elements the table can't show.");
        }
        if (hasFieldOutside(element, isNested ? NESTED_ELEMENT_TABLE_FIELDS : URL_ELEMENT_TABLE_FIELDS)) {
            throw Error("A collection with element fields the table can't show.");
        }
        if (isNested) {
            checkCollectionElements(element.elements as SupportedElementType[]);
        }
    }
}

type SampleSheetRowValues = CellValueType[];

/**
 * The sample sheet a target carries, with each element's row, or undefined for a target without one.
 * Throws -- which shows the raw request instead of the table -- for a sheet the table can't show in
 * full, since whatever it left out would still be imported.
 */
function sampleSheetOf(
    target: AnyFetchTarget,
): { columnDefinitions: FetchSampleSheetColumn[]; rowsByName: Map<string, SampleSheetRowValues> } | undefined {
    const columnDefinitions = "column_definitions" in target ? target.column_definitions : undefined;
    const targetRows = ("rows" in target && target.rows) || {};
    const isSheet = "collection_type" in target && target.collection_type === "sample_sheet";
    if (!isSheet) {
        if (columnDefinitions?.length || Object.keys(targetRows).length) {
            throw Error("Sample sheet columns on a target that is not a sample sheet.");
        }
        return undefined;
    }
    if (!columnDefinitions?.length) {
        throw Error("A sample sheet without column definitions.");
    }
    // Renaming an element would silently break these references, and sheet columns are read-only here.
    if (columnDefinitions.some((column) => column.type === "element_identifier")) {
        throw Error("Sample sheet columns that refer to other elements.");
    }
    const rowsByName = new Map<string, SampleSheetRowValues>();
    const elements = ("elements" in target ? target.elements : []) as SupportedElementType[];
    for (const element of elements) {
        const name = element.name?.toString();
        // The table shows only URL elements; anything else would be hidden, then dropped on edit.
        if (!name || rowsByName.has(name) || !("src" in element) || element.src !== "url") {
            throw Error("A sample sheet whose elements are not uniquely named URLs.");
        }
        // As on the server, the target's rows take precedence over an element's own.
        const row = Object.prototype.hasOwnProperty.call(targetRows, name) ? targetRows[name] : element.row;
        if (!row || row.length !== columnDefinitions.length) {
            throw Error(`Sample sheet row for ${name} is missing or has the wrong number of values.`);
        }
        rowsByName.set(name, row);
    }
    if (Object.keys(targetRows).some((name) => !rowsByName.has(name))) {
        throw Error("Sample sheet rows for elements the target doesn't have.");
    }
    return { columnDefinitions, rowsByName };
}

export type SupportedElementType = UrlDataElement | NestedElement;

function cellValue(
    table: FetchTable,
    rowIndex: number,
    columnType: ParsedFetchWorkbookColumnType,
    columnTypeIndex: number = 0,
): CellValueType {
    const columnKey = new DerivedColumn(columnType, columnTypeIndex, "").key();
    const row = table.rows[rowIndex] as RowType;
    const value = row[columnKey];
    if (value === undefined) {
        throw Error(`Error processing table - somehow data is not as expected.`);
    }
    return value;
}

function nestedItemWithIdentifier(elements: SupportedElementType[], identifier: string): SupportedElementType {
    const nestedElementIndex = elements.findIndex((e) => e.name === identifier);
    if (nestedElementIndex === -1) {
        // type hack here to circumvent poor generation of type from API, do not
        // want to force specify a bunch of unspecified properties on the nested element
        const newNestedElement: SupportedElementType = {
            name: identifier,
        } as unknown as SupportedElementType;
        elements.push(newNestedElement);
        return newNestedElement;
    } else {
        return elements[nestedElementIndex] as NestedElement;
    }
}

function fillUrlElementForRow(element: UrlDataElement, table: FetchTable, rowIndex: number) {
    // Collection elements are created bare by nestedItemWithIdentifier; the fetch API needs the src.
    element.src = "url";
    for (const column of table.columns) {
        if (column.type === "name") {
            element.name = cellValue(table, rowIndex, "name") ?? undefined;
        } else if (column.type === "url") {
            element.url = cellValue(table, rowIndex, "url") as string;
        } else if (column.type === "file_type") {
            element.ext = cellValue(table, rowIndex, "file_type")?.toString() || "auto";
        } else if (column.type === "dbkey") {
            element.dbkey = cellValue(table, rowIndex, "dbkey")?.toString() || "?";
        } else if (column.type === "to_posix_lines") {
            element.to_posix_lines = cellValue(table, rowIndex, "to_posix_lines") === true;
        } else if (column.type === "deferred") {
            element.deferred = cellValue(table, rowIndex, "deferred") === true;
        } else if (column.type === "info") {
            element.info = cellValue(table, rowIndex, "info")?.toString() || null;
        } else if (column.type === "space_to_tab") {
            element.space_to_tab = cellValue(table, rowIndex, "space_to_tab") === true;
        } else if (column.type === "auto_decompress") {
            element.auto_decompress = cellValue(table, rowIndex, "auto_decompress") === true;
        } else if (column.type === "name_tag") {
            const nameTag = cellValue(table, rowIndex, "name_tag", column.type_index);
            if (nameTag) {
                element.tags = element.tags || [];
                element.tags.push(`name:${nameTag}`);
            }
        } else if (column.type === "group_tags") {
            const groupTag = cellValue(table, rowIndex, "group_tags", column.type_index);
            if (groupTag) {
                element.tags = element.tags || [];
                element.tags.push(`group:${groupTag}`);
            }
        } else if (column.type === "tags") {
            const tag = cellValue(table, rowIndex, "tags", column.type_index);
            if (tag) {
                element.tags = element.tags || [];
                element.tags.push(tag.toString());
            }
        }
    }
    const hashes = rowHashes(table, rowIndex);
    if (hashes.length) {
        element.hashes = hashes;
    }
}

const HASH_COLUMNS: [ParsedFetchWorkbookColumnType, HashFunctionName][] = [
    ["hash_md5", "MD5"],
    ["hash_sha1", "SHA-1"],
    ["hash_sha256", "SHA-256"],
    ["hash_sha512", "SHA-512"],
];

function rowHashes(table: FetchTable, rowIndex: number): FetchDatasetHash[] {
    const hashes: FetchDatasetHash[] = [];
    for (const [columnType, hashFunction] of HASH_COLUMNS) {
        if (table.columns.some((column) => column.type === columnType)) {
            const hashValue = cellValue(table, rowIndex, columnType);
            if (hashValue) {
                hashes.push({ hash_function: hashFunction, hash_value: String(hashValue) });
            }
        }
    }
    return hashes;
}

function fillNestedElementForRow(
    elements: SupportedElementType[],
    table: FetchTable,
    rowIndex: number,
    collectionTypeParts: string[],
    currentCollectionTypePartIndex: number,
) {
    const collectionTypePart = collectionTypeParts[currentCollectionTypePartIndex];
    let identifier: string;
    if (collectionTypePart === "list") {
        identifier = cellValue(table, rowIndex, "list_identifiers", currentCollectionTypePartIndex) as string;
    } else if (collectionTypePart === "paired") {
        // A collection type has at most one paired rank, so its column is always the first of its kind.
        identifier = cellValue(table, rowIndex, "paired_identifier") as string;
    } else if (collectionTypePart === "paired_or_unpaired") {
        identifier = cellValue(table, rowIndex, "paired_or_unpaired_identifier") as string;
    } else {
        throw Error(`Unsupported collection type part encountered: ${collectionTypePart}.`);
    }
    const nestedElement = nestedItemWithIdentifier(elements, identifier);
    if (currentCollectionTypePartIndex < collectionTypeParts.length - 1) {
        const nestedNestedElement = nestedElement as NestedElement;
        nestedNestedElement.elements = nestedNestedElement.elements ?? [];
        fillNestedElementForRow(
            nestedNestedElement.elements as SupportedElementType[],
            table,
            rowIndex,
            collectionTypeParts,
            currentCollectionTypePartIndex + 1,
        );
    } else {
        fillUrlElementForRow(nestedElement as UrlDataElement, table, rowIndex);
    }
}

function tableRowsToUrlElements(fetchTable: FetchTable): SupportedElementType[] {
    const items: SupportedElementType[] = [];
    const isCollection = fetchTable.isCollection;
    if (isCollection) {
        const collectionType = fetchTable.collectionType || null;
        const parts = collectionType ? collectionTypeParts(collectionType) : [];
        for (let rowIndex = 0; rowIndex < fetchTable.rows.length; rowIndex++) {
            fillNestedElementForRow(items, fetchTable, rowIndex, parts, 0);
        }
    } else {
        for (let rowIndex = 0; rowIndex < fetchTable.rows.length; rowIndex++) {
            const urlElement = {
                src: "url",
            } as unknown as UrlDataElement;
            fillUrlElementForRow(urlElement, fetchTable, rowIndex);
            items.push(urlElement);
        }
    }
    return items;
}

export type SupportedRequestTarget = HdasUploadTarget | HdcaUploadTarget;

/**
 * Puts each table row's sheet values on its element. They go on the elements rather than in the target's
 * rows, which is keyed by element name: the fetch API's request walkers rewrite dict keys like "items"
 * and "src" wherever they occur, so an element named that way would lose its row.
 */
function attachSampleSheetRows(
    fetchTable: FetchTable,
    elements: SupportedElementType[],
    columnDefinitions: FetchSampleSheetColumn[],
) {
    const keys = sampleSheetColumnKeys(columnDefinitions);
    const rowsByName = new Map(
        fetchTable.rows.map((row, rowIndex) => [
            String(cellValue(fetchTable, rowIndex, "list_identifiers")),
            keys.map((key) => row[key] ?? null),
        ]),
    );
    for (const element of elements) {
        element.row = rowsByName.get(String(element.name));
    }
}

export function tableToRequest(fetchTable: FetchTable): SupportedRequestTarget {
    const elements = tableRowsToUrlElements(fetchTable);
    const autoDecompress = fetchTable.autoDecompress;
    if (fetchTable.isCollection) {
        const target = {
            collection_type: fetchTable.collectionType || null,
            name: fetchTable.collectionName,
            elements: elements,
            auto_decompress: autoDecompress,
            destination: { type: "hdca" },
        } as HdcaUploadTarget;
        if (fetchTable.sampleSheetColumns) {
            target.column_definitions = fetchTable.sampleSheetColumns;
            attachSampleSheetRows(fetchTable, elements, fetchTable.sampleSheetColumns);
            // Rows from the original target would be keyed by names that may have changed.
            target.rows = undefined;
        }
        return target;
    } else {
        return {
            destination: { type: "hdas" },
            elements: elements,
            auto_decompress: autoDecompress,
        } as HdasUploadTarget;
    }
}
