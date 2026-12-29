import { computed, ref } from "vue";

export function useTableSummary() {
    const rawValue = ref<string>("");

    const table = computed(() => {
        return rawToTable(rawValue.value);
    });

    const columnCount = computed<number>(() => {
        const tableVal = table.value;
        if (tableVal && tableVal.length) {
            return tableVal[0]?.length || 0;
        } else {
            return 0;
        }
    });

    const isJaggedData = computed<boolean>(() => {
        const tableVal = table.value;
        const columnCountVal = columnCount.value;
        for (const row of tableVal) {
            if (row.length != columnCountVal) {
                return true;
            }
        }
        return false;
    });

    const jaggedDataWarning = computed<string | undefined>(() => {
        if (isJaggedData.value) {
            return "This data contains a different number of columns per-row, this probably shouldn't be used as is.";
        } else {
            return undefined;
        }
    });
    return {
        rawValue,
        isJaggedData,
        jaggedDataWarning,
        columnCount,
        table,
    };
}

/** Splits text into rows. `keepBlankLines` keeps blank lines below the first row, as rows without cells. */
export function rawToTable(content: string, { keepBlankLines = false } = {}): string[][] {
    const hasContent = (line: string) => line.trim().length > 0;
    // Have pasted data, data from a history dataset, or FTP list.
    const allLines = content.split(/\r\n|\n|\r/);
    const firstLine = allLines.find(hasContent);
    if (firstLine === undefined) {
        return [];
    }
    const lines = keepBlankLines ? allLines.slice(allLines.indexOf(firstLine)) : allLines.filter(hasContent);
    // Really poor tabular parser - we should get a library for this or expose options? I'm not
    // sure.
    const regex = firstLine.includes("\t") ? /\t/ : /\s+/;
    return lines.map((line) => (hasContent(line) ? line.split(regex) : []));
}
