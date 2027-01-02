import { isMap, isNode, isScalar, isSeq, LineCounter, type Node, parseDocument, Scalar } from "yaml";

import type { components } from "@/api/schema";

export type UserToolProblem = components["schemas"]["UserToolProblem"];

export interface ToolSourceMarker {
    message: string;
    severity: "error" | "warning";
    // All four are 1-based, which is Monaco's shape.
    startLineNumber: number;
    startColumn: number;
    endLineNumber: number;
    endColumn: number;
}

type ProblemPath = NonNullable<UserToolProblem["path"]>;
type MarkerRange = Pick<ToolSourceMarker, "startLineNumber" | "startColumn" | "endLineNumber" | "endColumn">;

interface SourceText {
    lines: string[];
    lineCounter: LineCounter;
}

interface Reached {
    node: Node | null;
    /** The key of the mapping entry whose value `node` is; null for a list item. */
    key: Node | null;
}

function childAt(parent: Node | null, segment: string | number): Reached | undefined {
    if (isMap(parent)) {
        // The server's model turns inputs and outputs written as a mapping into lists, so it indexes their entries.
        const pair =
            typeof segment === "number"
                ? parent.items[segment]
                : parent.items.find((item) => isScalar(item.key) && String(item.key.value) === segment);
        if (pair) {
            return { node: isNode(pair.value) ? pair.value : null, key: isNode(pair.key) ? pair.key : null };
        }
    } else if (isSeq(parent) && typeof segment === "number") {
        const item = parent.items[segment];
        if (isNode(item)) {
            return { node: item, key: null };
        }
    }
    return undefined;
}

/** The deepest node the path leads to, and whether the whole path led there. */
function walk(root: Node | null, path: ProblemPath): { reached?: Reached; complete: boolean } {
    let reached: Reached | undefined;
    for (const segment of path) {
        const next = childAt(reached ? reached.node : root, segment);
        if (!next) {
            return { reached, complete: false };
        }
        reached = next;
    }
    return { reached, complete: true };
}

function restOfLine(source: SourceText, lineNumber: number, startColumn = 1): MarkerRange {
    const line = source.lines[lineNumber - 1] ?? "";
    return { startLineNumber: lineNumber, startColumn, endLineNumber: lineNumber, endColumn: line.length + 1 };
}

function betweenOffsets(source: SourceText, start: number, end: number): MarkerRange {
    const from = source.lineCounter.linePos(start);
    const to = source.lineCounter.linePos(end);
    return { startLineNumber: from.line, startColumn: from.col, endLineNumber: to.line, endColumn: to.col };
}

/** The range of a position inside a literal block's value, or undefined when it cannot be placed in the text. */
function insideLiteralBlock(
    source: SourceText,
    scalar: Scalar,
    start: number,
    end: number,
    problem: UserToolProblem,
): MarkerRange | undefined {
    // Only a literal block keeps its lines as written; folding and quoting move the text.
    if (scalar.type !== Scalar.BLOCK_LITERAL || typeof scalar.value !== "string" || !problem.line) {
        return undefined;
    }
    const lineNumber = source.lineCounter.linePos(start).line + problem.line;
    const lineStart = source.lineCounter.lineStarts[lineNumber - 1];
    const written = source.lines[lineNumber - 1];
    const decoded = scalar.value.split("\n")[problem.line - 1];
    if (lineStart === undefined || lineStart >= end || written === undefined || decoded === undefined) {
        return undefined;
    }
    if (!written.endsWith(decoded)) {
        return undefined;
    }
    const indent = written.length - decoded.length;
    return restOfLine(source, lineNumber, indent + (problem.column ?? 1));
}

function problemRange(source: SourceText, root: Node | null, problem: UserToolProblem): MarkerRange {
    const { reached, complete } = walk(root, problem.path ?? []);
    if (!reached) {
        return restOfLine(source, 1);
    }
    const { node, key } = reached;
    if (complete && isScalar(node) && node.range && node.range[1] > node.range[0]) {
        const [start, end] = node.range;
        return insideLiteralBlock(source, node, start, end, problem) ?? betweenOffsets(source, start, end);
    }
    if (key?.range) {
        return betweenOffsets(source, key.range[0], key.range[1]);
    }
    if (node?.range) {
        const start = source.lineCounter.linePos(node.range[0]);
        return restOfLine(source, start.line, start.col);
    }
    return restOfLine(source, 1);
}

// Monaco does not draw an empty range, and a key with no value yet has one.
function neverEmpty(range: MarkerRange): MarkerRange {
    const endsAfterStart =
        range.endLineNumber > range.startLineNumber ||
        (range.endLineNumber === range.startLineNumber && range.endColumn > range.startColumn);
    if (endsAfterStart) {
        return range;
    }
    return { ...range, endLineNumber: range.startLineNumber, endColumn: range.startColumn + 1 };
}

function formatPath(path: ProblemPath): string {
    let rendered = "";
    for (const segment of path) {
        if (typeof segment === "number") {
            rendered += `[${segment}]`;
        } else {
            rendered += rendered ? `.${segment}` : segment;
        }
    }
    return rendered;
}

// The rule the server's format_user_tool_problem follows: only a schema message needs its path to make sense.
function problemMessage(problem: UserToolProblem): string {
    if (problem.check === "schema" && problem.path?.length) {
        return `${formatPath(problem.path)}: ${problem.message}`;
    }
    return problem.message;
}

function splitLines(source: string): string[] {
    return source.split(/\r?\n/);
}

/** One marker per problem, in the order given, each on the part of `source` its path names. */
export function problemMarkers(source: string, problems: UserToolProblem[]): ToolSourceMarker[] {
    const lineCounter = new LineCounter();
    const root = parseDocument(source, { lineCounter }).contents;
    const text: SourceText = { lines: splitLines(source), lineCounter };
    return problems.map((problem) => ({
        message: problemMessage(problem),
        severity: problem.severity,
        ...neverEmpty(problemRange(text, root, problem)),
    }));
}

/** An error marker over all of line 1, for a request the server answered with an error. */
export function requestErrorMarker(source: string, message: string): ToolSourceMarker {
    const lines = splitLines(source);
    const firstLine: MarkerRange = {
        startLineNumber: 1,
        startColumn: 1,
        endLineNumber: 1,
        endColumn: (lines[0] ?? "").length + 1,
    };
    return { message, severity: "error", ...neverEmpty(firstLine) };
}
