import type { ColDef, ValueSetterFunc, ValueSetterParams } from "ag-grid-community";
import { describe, expect, it, vi } from "vitest";

import { enforceColumnUniqueness } from "./gridHelpers";

vi.mock("@/composables/toast", () => ({ Toast: { error: vi.fn() } }));

function setIdentifier(newValue: unknown, otherRows: Record<string, unknown>[] = []) {
    const colDef: ColDef = { field: "list_identifiers" };
    enforceColumnUniqueness(colDef);
    const data: Record<string, unknown> = { list_identifiers: "a.bed" };
    const nodes = [{ rowIndex: 0, data }, ...otherRows.map((row, index) => ({ rowIndex: index + 1, data: row }))];
    const params = {
        newValue,
        data,
        colDef,
        node: nodes[0],
        api: { forEachNode: (callback: (node: unknown) => void) => nodes.forEach(callback) },
    } as unknown as ValueSetterParams;
    const accepted = (colDef.valueSetter as ValueSetterFunc)(params);
    return { accepted, value: data.list_identifiers };
}

describe("enforceColumnUniqueness", () => {
    it("accepts a new unique identifier", () => {
        expect(setIdentifier("b.bed", [{ list_identifiers: "c.bed" }])).toEqual({ accepted: true, value: "b.bed" });
    });

    it("refuses an identifier another row already has", () => {
        expect(setIdentifier("c.bed", [{ list_identifiers: "c.bed" }])).toEqual({ accepted: false, value: "a.bed" });
    });

    it.each(["", "   ", null, undefined])("refuses an empty identifier (%j)", (newValue) => {
        expect(setIdentifier(newValue)).toEqual({ accepted: false, value: "a.bed" });
    });
});
