import { describe, expect, test } from "vitest";

import { HistoryFilters } from "@/components/History/HistoryFilters";
import { getHistoryListFilters } from "@/components/History/historyList";
import Filtering, { compare, contains, equals } from "@/utils/filtering";

const filterTexts = [
    "name:'name of item' hid>10 hid<100 create-time>'2021-01-01' update-time<'2022-01-01' state:success extension:ext tag:first deleted:False visible:'TRUE'",
    'name:"name of item" hid_gt:10 hid-lt:100 create_time-gt:"2021-01-01" update_time-lt:\'2022-01-01\' state:sUccEss extension:EXT tag:FirsT deleted:false visible:true',
];
const sampleFilters = [
    {
        filters: {
            deleted: "true",
            visible: null,
            invalid: "value",
        },
        validFilters: {
            deleted: true,
        },
        invalidFilters: {
            invalid: "value",
            visible: null,
        },
        validText: "deleted:true visible:any",
    },
    {
        filters: {
            deleted: "any",
            related: 10,
            hid_gt: 5,
            hid_less_than: 20,
        },
        validFilters: {
            deleted: "any",
            related: 10,
            hid_gt: 5,
        },
        invalidFilters: {
            hid_less_than: 20,
        },
        validText: "deleted:any related:10 hid>5 visible:any",
    },
];

describe("filtering", () => {
    test("parse default filter", () => {
        let queryDict = HistoryFilters.getQueryDict("");
        expect(queryDict["deleted"]).toBe(false);
        expect(queryDict["visible"]).toBe(true);
        queryDict = HistoryFilters.getQueryDict("deleted:true");
        expect(queryDict["deleted"]).toBe(true);
        expect(queryDict["visible"]).toBeUndefined();
        queryDict = HistoryFilters.getQueryDict("visible:false");
        expect(queryDict["deleted"]).toBeUndefined;
        expect(queryDict["visible"]).toBe(false);
        queryDict = HistoryFilters.getQueryDict("extension:ext");
        expect(queryDict["extension-eq"]).toBe("ext");
        expect(queryDict["deleted"]).toBe(false);
        expect(queryDict["visible"]).toBe(true);
    });
    test("parse name filter", () => {
        const filters = HistoryFilters.getFiltersForText("name of item");
        expect(filters[0][0]).toBe("name");
        expect(filters[0][1]).toBe("name of item");
        const queryDict = HistoryFilters.getQueryDict("name of item");
        expect(queryDict["name-contains"]).toBe("name of item");
    });
    test("parse any for default parameters", () => {
        const filters = HistoryFilters.getFiltersForText("deleted:any");
        expect(filters.length).toBe(0);
        const queryDict = HistoryFilters.getQueryDict("deleted:any");
        expect(Object.keys(queryDict).length).toBe(0);
        const filtersAny = HistoryFilters.getFiltersForText("name:any");
        expect(filtersAny[0][0]).toBe("name");
        expect(filtersAny[0][1]).toBe("any");
    });
    test("parse check filter", () => {
        expect(HistoryFilters.checkFilter(filterTexts[0], "name", "name of item")).toBe(true);
        expect(HistoryFilters.checkFilter(filterTexts[0], "tag", "first")).toBe(true);
        expect(HistoryFilters.checkFilter(filterTexts[0], "tag", "second")).toBe(false);
        expect(HistoryFilters.checkFilter(filterTexts[0], "deleted", "false")).toBe(true);
        expect(HistoryFilters.checkFilter(filterTexts[0], "visible", true)).toBe(true);
        expect(HistoryFilters.checkFilter(filterTexts[0], "visible", "false")).toBe(false);
    });
    test("parse get filter value", () => {
        expect(HistoryFilters.getFilterValue(filterTexts[0], "name")).toBe("name of item");
        expect(HistoryFilters.getFilterValue(filterTexts[0], "hid_gt")).toBe("10");
        expect(HistoryFilters.getFilterValue(filterTexts[0], "hid_lt")).toBe("100");
        expect(HistoryFilters.getFilterValue(filterTexts[0], "tag")).toBe("first");
        expect(HistoryFilters.getFilterValue(filterTexts[0], "deleted")).toBe(false);
        expect(HistoryFilters.getFilterValue(filterTexts[0], "visible")).toBe(true);
        expect(HistoryFilters.getFilterValue(filterTexts[0], "invalid")).toBe(undefined);
        expect(HistoryFilters.getFilterValue(filterTexts[1], "hid_gt")).toBe("10");
        expect(HistoryFilters.getFilterValue(filterTexts[1], "create_time_gt")).toBe("2021-01-01");
        expect(HistoryFilters.getFilterValue(filterTexts[1], "create_time_gt", true)).toBe(1609459200);
        expect(HistoryFilters.getFilterValue("", "deleted")).toBe(false);
        expect(HistoryFilters.getFilterValue("", "visible")).toBe(true);
        expect(HistoryFilters.getFilterValue("name_eq:Select", "name")).toBe(undefined);
        // name_eq is an equals key, so its case is preserved even unquoted
        expect(HistoryFilters.getFilterValue("name_eq:Select", "name_eq")).toBe("Select");
    });
    test("parse get valid filters and settings", () => {
        sampleFilters.forEach((sample) => {
            const { validFilters, invalidFilters } = HistoryFilters.getValidFilters(sample.filters);
            expect(validFilters).toEqual(sample.validFilters);
            expect(invalidFilters).toEqual(sample.invalidFilters);
            expect(HistoryFilters.getFilterText(sample.filters)).toEqual(sample.validText);
        });
    });
    test("parse filter text as entries", () => {
        filterTexts.forEach((filterText, i) => {
            const filters = HistoryFilters.getFiltersForText(filterText);
            expect(filters[0][0]).toBe("name");
            expect(filters[0][1]).toBe("name of item");
            expect(filters[1][0]).toBe("hid_gt");
            expect(filters[1][1]).toBe("10");
            expect(filters[2][0]).toBe("hid_lt");
            expect(filters[2][1]).toBe("100");
            expect(filters[3][0]).toBe("create_time_gt");
            expect(filters[3][1]).toBe("2021-01-01");
            expect(filters[4][0]).toBe("update_time_lt");
            expect(filters[4][1]).toBe("2022-01-01");
            // state and extension use equals() as their handler, but aren't dedicated `_eq`
            // sibling keys, so they still fold to lower case when unquoted like any other key
            expect(filters[5][0]).toBe("state");
            expect(filters[5][1]).toBe("success");
            expect(filters[6][0]).toBe("extension");
            expect(filters[6][1]).toBe("ext");
            expect(filters[7][0]).toBe("tag");
            expect(filters[7][1]).toBe("first");
            expect(filters[8][0]).toBe("deleted");
            expect(filters[8][1]).toBe("false");
            expect(filters[9][0]).toBe("visible");
            // filterTexts[0] quotes `visible:'TRUE'`, so its parsed value keeps the original
            // case; filterTexts[1] uses the bare `visible:true`. toBool folds both downstream.
            expect(filters[9][1]).toBe(i === 0 ? "TRUE" : "true");
            const filters_eq = HistoryFilters.getFiltersForText('genome_build_eq:"hg19"');
            expect(filters_eq[0][0]).toBe("genome_build_eq");
            expect(filters_eq[0][1]).toBe("hg19");
        });
    });
    test("parse filter text as query dictionary", () => {
        filterTexts.forEach((filterText, i) => {
            const queryDict = HistoryFilters.getQueryDict(filterText);
            // both fixtures quote the name (`name:'name of item'`) but the value has a space
            expect(queryDict["name-contains"]).toBe("name of item");
            expect(queryDict["name-eq"]).toBeUndefined();
            expect(queryDict["hid-gt"]).toBe("10");
            expect(queryDict["hid-lt"]).toBe("100");
            expect(queryDict["create_time-gt"]).toBe(1609459200);
            expect(queryDict["update_time-lt"]).toBe(1640995200);
            // state and extension use equals() as their handler, but aren't dedicated `_eq`
            // sibling keys, so they still fold to lower case when unquoted like any other key
            expect(queryDict["state-eq"]).toBe("success");
            expect(queryDict["extension-eq"]).toBe("ext");
            expect(queryDict["tag"]).toBe("first");
            expect(queryDict["deleted"]).toBe(false);
            expect(queryDict["visible"]).toBe(true);
        });
        const queryDict = HistoryFilters.getQueryDict("name_eq:'name of item'");
        expect(queryDict["name-eq"]).toBe("name of item");
    });
    test("apply valid filters to existing filterText", () => {
        expect(HistoryFilters.applyFiltersToText(sampleFilters[0].filters, "")).toEqual("deleted:true visible:true");
        expect(HistoryFilters.applyFiltersToText(sampleFilters[1].filters, "")).toEqual(
            "deleted:any visible:true related:10 hid>5",
        );
        expect(
            HistoryFilters.applyFiltersToText(
                { hid_lt: 100, create_time_gt: "2021-01-01", state: "success", tag: "first" },
                "",
            ),
        ).toEqual("hid<100 create_time>2021-01-01 state:success tag:first");
        expect(
            HistoryFilters.applyFiltersToText(
                { hid_lt: 100, create_time_gt: "2021-01-01", state: "success", tag: "first" },
                filterTexts[0],
                true,
            ),
        ).toEqual("name:'name of item' hid>10 update_time<2022-01-01 extension:ext");
        expect(HistoryFilters.applyFiltersToText({ deleted: "any", visible: true }, "")).toEqual(
            "deleted:any visible:true",
        );
        expect(HistoryFilters.applyFiltersToText({ deleted: "any" }, "deleted:any visible:true", true)).toEqual(
            "visible:true deleted:any",
        );
        // a caller removing a filter has no real value to give it, so an empty string must
        // still remove the key instead of being rejected as an invalid filter value
        expect(HistoryFilters.applyFiltersToText({ tag: "" }, "tag:first state:success", true)).toEqual(
            "state:success",
        );
    });
    test("parses a key:value pair whose value itself contains a colon, like a timestamp", () => {
        // splitKeyOpValue's regex used to match the LAST `:`/`>`/`<` in the pair instead of the
        // first, so a value like a full timestamp (which has its own colons) got misparsed
        expect(HistoryFilters.getFilterValue("update_time>2024-01-01T10:30:00", "update_time_gt")).toBe(
            "2024-01-01t10:30:00",
        );
    });
    test("parses a quoted value containing its own colon, like a name:value tag", () => {
        // Same bug, different shape: a quoted tag value (e.g. clicking a `project:lung` tag chip)
        // also has its own colon, which the greedy regex matched instead of the key's.
        expect(HistoryFilters.getFilterValue("tag:'project:lung'", "tag")).toBe("project:lung");
    });
    test("set a single valid filter to existing filterText", () => {
        expect(HistoryFilters.setFilterValue("", "deleted", "any")).toEqual("deleted:any visible:true");
        expect(HistoryFilters.setFilterValue("deleted:any visible:true", "deleted", "false")).toEqual("");
        expect(HistoryFilters.setFilterValue("", "deleted", "true")).toEqual("deleted:true visible:true");
        expect(HistoryFilters.setFilterValue("hid<299", "create_time_gt", "11-09-1981")).toEqual(
            "hid<299 create_time>11-09-1981",
        );
        expect(HistoryFilters.setFilterValue("hid<299", "create_time_lt", "11-09-1981")).toEqual(
            "hid<299 create_time<11-09-1981",
        );
        expect(HistoryFilters.setFilterValue("hid<299", "a_created_time_gt", "11-09-1981")).toEqual("hid<299");
        // setting the same value again removes it, whatever the case of the value
        expect(HistoryFilters.setFilterValue("tag:test", "tag", "test")).toEqual("");
        expect(HistoryFilters.setFilterValue("", "tag", "GFF3")).toEqual("tag:GFF3");
        expect(HistoryFilters.setFilterValue("tag:GFF3", "tag", "GFF3")).toEqual("");
    });
    test("validate filtering of a history item", () => {
        const item = {
            create_time: "2021-06-01",
            extension: "ext",
            deleted: false,
            hid: 11,
            name: "contains the name of item.",
            state: "success",
            tags: ["first", "second"],
            update_time: "2021-06-01",
            visible: true,
        };
        filterTexts.forEach((filterText) => {
            const filters = HistoryFilters.getFiltersForText(filterText);
            expect(HistoryFilters.testFilters(filters, { ...item })).toBe(true);
            expect(HistoryFilters.testFilters(filters, { ...item, hid: 10 })).toBe(false);
            expect(HistoryFilters.testFilters(filters, { ...item, hid: 100 })).toBe(false);
            expect(HistoryFilters.testFilters(filters, { ...item, hid: 99 })).toBe(true);
            expect(HistoryFilters.testFilters(filters, { ...item, state: "error" })).toBe(false);
            expect(HistoryFilters.testFilters(filters, { ...item, create_time: "2021-01-01" })).toBe(false);
            expect(HistoryFilters.testFilters(filters, { ...item, create_time: "2021-01-02" })).toBe(true);
            expect(HistoryFilters.testFilters(filters, { ...item, update_time: "2022-01-01" })).toBe(false);
            expect(HistoryFilters.testFilters(filters, { ...item, update_time: "2021-12-31" })).toBe(true);
            expect(HistoryFilters.testFilters(filters, { ...item, tags: ["second"] })).toBe(false);
            expect(HistoryFilters.testFilters(filters, { ...item, visible: false })).toBe(false);
            expect(HistoryFilters.testFilters(filters, { ...item, deleted: true })).toBe(false);
            expect(HistoryFilters.testFilters(filters, { ...item, deleted: "nottrue" })).toBe(true);
        });
    });
    test("Parsing & sync of filters", () => {
        // Expected parsed filters
        const parsedFilters = {
            name: "name of item",
            hid_gt: "10",
            hid_lt: "100",
            create_time_gt: "2021-01-01",
            update_time_lt: "2022-01-01",
            state: "success",
            extension: "ext",
            tag: "first",
            deleted: "false",
            visible: "true",
        };
        // iterate through filterTexts and compare with parsedFilters. filterTexts[0] quotes
        // `visible:'TRUE'`, so its parsed value keeps the original case; filterTexts[1] writes
        // `state`/`extension` in mixed case unquoted, which still folds to lower case since
        // neither is a dedicated `_eq` sibling key.
        filterTexts.forEach((filterText, i) => {
            const expected = i === 0 ? { ...parsedFilters, visible: "TRUE" } : parsedFilters;
            expect(Object.fromEntries(HistoryFilters.getFiltersForText(filterText))).toEqual(expected);
        });
    });
    test("named tag (hash) conversion", () => {
        const filters = HistoryFilters.getFiltersForText("tag:#test");
        expect(filters[0][0]).toBe("tag");
        expect(filters[0][1]).toBe("#test");
        const filtersQuote = HistoryFilters.getFiltersForText("tag:'#test me'");
        expect(filtersQuote[0][0]).toBe("tag");
        expect(filtersQuote[0][1]).toBe("#test me");
        const filtersQuoteDouble = HistoryFilters.getFiltersForText('tag:"#test me"');
        expect(filtersQuoteDouble[0][0]).toBe("tag");
        expect(filtersQuoteDouble[0][1]).toBe("#test me");
        const queryDict = HistoryFilters.getQueryDict("tag:#test");
        expect(queryDict["tag"]).toBe("name:test");
    });
});

/**
 * Quoting a keyed value (`name:'GREP'`) groups whitespace and preserves case, but is not itself
 * an exact-match request -- the backend query still uses the filter's normal `-contains`/`-eq`
 * handler. An unquoted value (`name:grep`) is folded to lower case. Exact match for a keyed
 * filter is requested with its dedicated `_eq` key (`name_eq:GREP`).
 */
describe("quoted filter values (case preserved, grouped, not routed to _eq)", () => {
    // A filter set with a `name`/`name_eq` sibling pair and no default filters, so the
    // parsed output isn't padded with `deleted`/`visible` defaults.
    const F = new Filtering(
        {
            name: { type: String, handler: contains("name"), menuItem: true },
            name_eq: { handler: equals("name"), menuItem: false },
            state: { type: String, handler: equals("state"), menuItem: true },
        },
        undefined,
        true,
    );

    test("getFiltersForText keeps original case for quoted values, folds unquoted", () => {
        expect(Object.fromEntries(F.getFiltersForText("name:'GREP'"))).toEqual({ name: "GREP" });
        expect(Object.fromEntries(F.getFiltersForText("name:GREP"))).toEqual({ name: "grep" });
        expect(Object.fromEntries(F.getFiltersForText('name:"GREP"'))).toEqual({ name: "GREP" });
    });

    test("getFiltersForText strips the surrounding quotes from the stored value", () => {
        const [[, value]] = F.getFiltersForText("name:'GREP'");
        expect(value).toBe("GREP");
        expect(value).not.toContain("'");
    });

    test("getQueryDict keeps a quoted keyed value on the normal -contains handler", () => {
        // quoted -> case preserved, but still `-contains`
        expect(F.getQueryDict("name:'GREP'")).toEqual({ "name-contains": "GREP" });
        // unquoted -> case-insensitive substring, lowercased
        expect(F.getQueryDict("name:GREP")).toEqual({ "name-contains": "grep" });
    });

    test("getQueryDict routes the explicit name_eq: key to an exact match, case preserved", () => {
        expect(F.getQueryDict("name_eq:GREP")).toEqual({ "name-eq": "GREP" });
        expect(F.getQueryDict("name_eq:'GREP'")).toEqual({ "name-eq": "GREP" });
    });

    test("getQueryString emits the case-preserved, still-contains query", () => {
        expect(F.getQueryString("name:'GREP'")).toBe("q=name-contains&qv=GREP");
        expect(F.getQueryString("name:grep")).toBe("q=name-contains&qv=grep");
    });

    test("state uses equals() as its handler, but is not a dedicated `_eq` sibling key, so it follows the normal quoted/unquoted case rule", () => {
        expect(F.getQueryDict("state:'OK'")).toEqual({ "state-eq": "OK" });
        expect(F.getQueryDict("state:OK")).toEqual({ "state-eq": "ok" });
    });

    test("getFilterText re-serializes a quoted single-word value unquoted", () => {
        // the quotes carried no distinct meaning once parsed, so they don't come back
        expect(F.getFilterText({ name: "GREP" }, false, "name:'GREP'")).toBe("name:GREP");
        expect(F.getFilterText({ name: "grep" }, false, "name:grep")).toBe("name:grep");
    });

    test("getFilterText keeps quoting values that contain a space", () => {
        expect(F.getFilterText({ name: "name of item" })).toBe("name:'name of item'");
    });

    test("getFilterValue returns the case-preserved value for a quoted filter", () => {
        expect(F.getFilterValue("name:'GREP'", "name")).toBe("GREP");
        expect(F.getFilterValue("name:grep", "name")).toBe("grep");
    });

    test("local testFilters matching is unaffected by quoting (stays case-insensitive)", () => {
        const quoted = HistoryFilters.getFiltersForText("name:'GREP'");
        const unquoted = HistoryFilters.getFiltersForText("name:grep");
        const item = { name: "my grep tool", deleted: false, visible: true };
        expect(HistoryFilters.testFilters(quoted, { ...item })).toBe(true);
        expect(HistoryFilters.testFilters(unquoted, { ...item })).toBe(true);
    });

    test("checkFilter stays case-insensitive for quoted values", () => {
        expect(HistoryFilters.checkFilter("name:'GREP'", "name", "grep")).toBe(true);
    });
});

/**
 * A single quoted bare token (`'Grep1'` typed on its own, with no `key:`) is an exact-match
 * request for the `autoFilterKey`: the quotes are stripped from the folded value, and the query
 * routes through the `_eq` handler like a keyed quoted value would. An unquoted bare token, or
 * more than one bare token, stays a plain case-insensitive substring search.
 */
describe("a lone quoted bare token routes autoFilterKey through exact match", () => {
    const F = new Filtering(
        {
            search: { type: String, handler: contains("search"), menuItem: true },
            search_eq: { handler: equals("search"), menuItem: false },
        },
        undefined,
        true,
        "search",
    );

    test("getFiltersForText strips the quotes when folding into autoFilterKey", () => {
        expect(Object.fromEntries(F.getFiltersForText("'Grep1'"))).toEqual({ search: "Grep1" });
        // an unquoted bare token is folded verbatim (the backend lowercases a `-contains` search)
        expect(Object.fromEntries(F.getFiltersForText("Grep1"))).toEqual({ search: "Grep1" });
    });

    test("getQueryDict routes the lone quoted bare token to the _eq handler", () => {
        expect(F.getQueryDict("'Grep1'")).toEqual({ "search-eq": "Grep1" });
        expect(F.getQueryDict("Grep1")).toEqual({ "search-contains": "Grep1" });
    });

    test("more than one bare token is a plain search, not an exact match", () => {
        expect(F.getQueryDict("foo 'Grep1'")["search-eq"]).toBeUndefined();
    });

    test("getFilterText writes the folded value back unlabeled, keeping its exact-match quotes", () => {
        expect(F.getFilterText({ search: "Grep1" }, false, "'Grep1'")).toBe("'Grep1'");
        // an unquoted bare token stays unquoted
        expect(F.getFilterText({ search: "Grep1" }, false, "Grep1")).toBe("Grep1");
    });

    test("the exact-match quotes survive applying another filter alongside the bare token", () => {
        // regression: the `key === unspecifiedTextKey` branch used to write the value before the
        // quoting could be applied, so adding a sibling filter silently dropped the exact match
        // (JobsFilters uses this shape: quoted bare text for an exact tool search, plus state:)
        const cf = new Filtering(
            {
                search: { type: String, handler: contains("search"), menuItem: true },
                search_eq: { handler: equals("search"), menuItem: false },
                state: { type: String, handler: equals("state"), menuItem: true },
            },
            undefined,
            true,
            "search",
        );
        expect(cf.applyFiltersToText({ state: "ok" }, "'Grep1'")).toBe("'Grep1' state:ok");
    });
});

describe("quote matching + unspecified text + autoFilterKey combined (JobsFilters-shaped)", () => {
    const JF = new Filtering(
        {
            tool_id: { type: String, handler: contains("tool_id"), menuItem: true },
            tool_id_eq: { handler: equals("tool_id"), menuItem: false },
            state: { type: String, handler: equals("state"), menuItem: true },
        },
        undefined,
        true,
        "tool_id",
    );

    test("unquoted unspecified text is a plain, case-folded contains search", () => {
        expect(JF.getQueryDict("grep1")).toEqual({ "tool_id-contains": "grep1" });
    });

    test("an explicit key:value stays -contains even when quoted", () => {
        expect(JF.getQueryDict("tool_id:foo")).toEqual({ "tool_id-contains": "foo" });
        expect(JF.getQueryDict("tool_id:'Foo'")).toEqual({ "tool_id-contains": "Foo" });
    });

    test("the explicit tool_id_eq: key requests an exact match, case preserved", () => {
        expect(JF.getQueryDict("tool_id_eq:Foo")).toEqual({ "tool_id-eq": "Foo" });
    });

    test("a quoted bare multi-word token is still an exact match (autoFilterKey's own syntax)", () => {
        expect(JF.getQueryDict("'Advanced Cut'")).toEqual({ "tool_id-eq": "Advanced Cut" });
    });

    test("a quoted bare token is an exact match, case preserved", () => {
        expect(JF.getQueryDict("'Grep1'")).toEqual({ "tool_id-eq": "Grep1" });
    });

    test("adding state: alongside a quoted bare token keeps the exact match (regression)", () => {
        const text = JF.applyFiltersToText({ state: "ok" }, "'Grep1'");
        expect(text).toBe("'Grep1' state:ok");
        expect(JF.getQueryDict(text)).toEqual({ "tool_id-eq": "Grep1", "state-eq": "ok" });
    });

    test("adding state: alongside an unquoted bare token stays a plain search", () => {
        const text = JF.applyFiltersToText({ state: "ok" }, "grep1");
        expect(text).toBe("grep1 state:ok");
        expect(JF.getQueryDict(text)).toEqual({ "tool_id-contains": "grep1", "state-eq": "ok" });
    });

    test("unspecified text alongside an explicit key:value does not itself become an exact match", () => {
        // two bare/keyed tokens for the same autoFilterKey -- only a LONE quoted bare token is exact
        expect(JF.getQueryDict("grep1 tool_id:foo")["tool_id-eq"]).toBeUndefined();
    });
});

/**
 * A keyed value's quotes are purely syntactic (grouping whitespace, preserving case) at any word
 * count, whether the user typed them or `getFilterText` added them to keep a value with a space
 * as one token. Neither case routes to the sibling `_eq` handler.
 */
describe("quoting a keyed value never implies exact match, at any word count", () => {
    test("getFilterText -> getQueryDict round-trip: a multi-word contains value stays contains", () => {
        const text = HistoryFilters.getFilterText({
            name: "foo bar",
            ...HistoryFilters.defaultFilters,
        });
        expect(text).toBe("name:'foo bar'");
        expect(HistoryFilters.getQueryDict(text)).toMatchObject({ "name-contains": "foo bar" });
        expect(HistoryFilters.getQueryDict(text)["name-eq"]).toBeUndefined();
    });

    test("a user-typed single-word quote also stays a contains search", () => {
        expect(HistoryFilters.getQueryDict("name:'GREP'")).toMatchObject({ "name-contains": "GREP" });
        expect(HistoryFilters.getQueryDict("name:'GREP'")["name-eq"]).toBeUndefined();
    });

    test("duplicate keys: the surviving occurrence's value and case win, both stay -contains", () => {
        expect(HistoryFilters.getQueryDict("name:'Exact' name:partial")).toMatchObject({
            "name-contains": "partial",
        });
        expect(HistoryFilters.getQueryDict("name:partial name:'Exact'")).toMatchObject({
            "name-contains": "Exact",
        });
    });
});

describe("plain text next to a MultiTags filter (history list advanced search)", () => {
    const filters = getHistoryListFilters("published");

    test("plain text stays separate from the tag across re-serialization", () => {
        const text = filters.getFilterText(
            Object.fromEntries(filters.getFiltersForText("abc tag:mytag", true, false)),
            false,
            "abc tag:mytag",
        );
        expect(text).toBe("abc tag:mytag");
        expect(Object.fromEntries(filters.getFiltersForText(text, true, false))).toEqual({
            name: "abc",
            tag: ["mytag"],
        });
    });

    test("setting the name after the tag keeps both filters", () => {
        const text = filters.setFilterValue(filters.setFilterValue("", "tag", "mytag"), "name", "abc");
        expect(Object.fromEntries(filters.getFiltersForText(text, true, false))).toEqual({
            name: "abc",
            tag: ["mytag"],
        });
    });
});

describe("plain text without an autoFilterKey (workflow list)", () => {
    const filters = new Filtering(
        {
            name: { handler: contains("name"), menuItem: true },
            tag: { type: "MultiTags", handler: contains("tag", "tag"), menuItem: true },
            deleted: { type: Boolean, boolType: "is", handler: equals("deleted", "deleted"), menuItem: true },
        },
        undefined,
        false,
    );
    const parsed = (text) => Object.fromEntries(filters.getFiltersForText(text, true, false));

    test("plain words are kept when the query is rebuilt from its filters", () => {
        expect(filters.getFilterText(parsed("rna tag:qc"), true, "rna tag:qc")).toBe("rna tag:qc");
        expect(filters.getFilterText(parsed("rna seq is:deleted"), true, "rna seq is:deleted")).toBe(
            "rna seq is:deleted",
        );
    });

    test("setting a filter keeps the words already typed", () => {
        expect(filters.applyFiltersToText({ tag: ["qc"] }, "rna")).toBe("rna tag:qc");
        expect(filters.setFilterValue("rna", "deleted", true)).toBe("rna is:deleted");
    });

    test("removing a filter keeps the words already typed", () => {
        expect(filters.applyFiltersToText({ tag: undefined }, "rna tag:qc", true)).toBe("rna");
    });

    test("without the typed text, only the filters are written", () => {
        expect(filters.getFilterText(parsed("rna tag:qc"), true)).toBe("tag:qc");
    });
});

describe("range filters without string quoting", () => {
    const filters = new Filtering(
        {
            name: { placeholder: "name", type: String, handler: contains("name"), menuItem: true },
            create_time: {
                placeholder: "create time",
                type: Date,
                handler: compare("create_time", "le"),
                isRangeInput: true,
                menuItem: true,
            },
        },
        undefined,
        false,
    );

    test("parses the `key>value` and `key<value` forms that range inputs write", () => {
        expect(Object.fromEntries(filters.getFiltersForText("create_time>2026-11-01 create_time<2026-11-02"))).toEqual({
            create_time_gt: "2026-11-01",
            create_time_lt: "2026-11-02",
        });
    });

    test("ends a multi-word value where a range filter starts", () => {
        expect(Object.fromEntries(filters.getFiltersForText("name:x y create_time>2026-11-01"))).toEqual({
            name: "x y",
            create_time_gt: "2026-11-01",
        });
    });

    test("keeps a `>` or `<` that doesn't follow a range filter's key in the value", () => {
        expect(Object.fromEntries(filters.getFiltersForText("name:rna seq>v2 <b"))).toEqual({ name: "rna seq>v2 <b" });
    });

    test("keeps a timestamp's colons in a range value", () => {
        expect(Object.fromEntries(filters.getFiltersForText("create_time>2026-11-01T10:30:00 name:x"))).toEqual({
            create_time_gt: "2026-11-01T10:30:00",
            name: "x",
        });
    });

    test("reads back the range text it writes", () => {
        const text = filters.applyFiltersToText({ create_time_gt: "2026-11-01", create_time_lt: "2026-11-02" }, "");
        expect(Object.fromEntries(filters.getFiltersForText(text))).toEqual({
            create_time_gt: "2026-11-01",
            create_time_lt: "2026-11-02",
        });
    });
});
