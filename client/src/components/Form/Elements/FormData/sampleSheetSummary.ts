import type { SampleSheetColumnDefinition } from "@/api";

/** Distinct values listed per column before the rest are counted as "more" */
export const MAX_SUMMARY_VALUES = 8;

type SampleSheetCell = string | number | boolean | null | undefined;

export interface SampleSheetColumnSummary {
    name: string;
    description?: string | null;
    /** Distinct non-empty values, in the order of the first row they appear in */
    values: string[];
    /** Distinct values left out because of the cap */
    hiddenCount: number;
}

function isEmptyCell(cell: SampleSheetCell): cell is null | undefined | "" {
    return cell === null || cell === undefined || cell === "";
}

/**
 * Summarize the values of each sample sheet column, skipping columns that are empty in every row.
 */
export function summarizeSampleSheetColumns(
    columnDefinitions: SampleSheetColumnDefinition[],
    rows: Array<SampleSheetCell[] | null | undefined>,
    maxValues = MAX_SUMMARY_VALUES,
): SampleSheetColumnSummary[] {
    const summaries: SampleSheetColumnSummary[] = [];
    columnDefinitions.forEach((definition, index) => {
        const distinct = new Set<string>();
        for (const row of rows) {
            const cell = row?.[index];
            if (!isEmptyCell(cell)) {
                distinct.add(String(cell));
            }
        }
        if (distinct.size === 0) {
            return;
        }
        const values = [...distinct];
        summaries.push({
            name: definition.name,
            description: definition.description,
            values: values.slice(0, maxValues),
            hiddenCount: Math.max(values.length - maxValues, 0),
        });
    });
    return summaries;
}
