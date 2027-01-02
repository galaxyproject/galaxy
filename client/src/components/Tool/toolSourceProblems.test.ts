import { describe, expect, it } from "vitest";

import { problemMarkers, requestErrorMarker, type UserToolProblem } from "./toolSourceProblems";

const SOURCE = `class: GalaxyUserTool
id: line_counter
name: Line counter
version: "1.0.0"
container: busybox
shell_command: |
  n="$(wc -l < "$INPUT)"
  cat out.txt > output.fastq
inputs:
  - name: input
    type: data
  - name: threshold
    type: integer
    min: abc
outputs:
  output:
    type: data
    format: 5
configfiles:
  - name: script.sh
    content: |-
      echo ok
      x="$(broken
  - name: folded.txt
    content: >
      folded $(text
      here
`;

function problem(check: UserToolProblem["check"], path: UserToolProblem["path"], extra: Partial<UserToolProblem> = {}) {
    return { check, severity: "error", message: "M", path, ...extra } as UserToolProblem;
}

const at = (startLineNumber: number, startColumn: number, endLineNumber: number, endColumn: number) => ({
    startLineNumber,
    startColumn,
    endLineNumber,
    endColumn,
});

describe("problemMarkers", () => {
    it.each([
        ["a key inside a list item", problem("schema", ["inputs", 1, "min"]), at(14, 10, 14, 13)],
        ["integer segment against a mapping", problem("schema", ["outputs", 0, "format"]), at(18, 13, 18, 14)],
        ["a top-level value", problem("container_allowlist", ["container"]), at(5, 12, 5, 19)],
        [
            "a template error in a | block",
            problem("templates", ["shell_command"], { line: 1, column: 4 }),
            at(7, 6, 7, 25),
        ],
        [
            "a template error in a |- block",
            problem("templates", ["configfiles", 0, "content"], { line: 2, column: 4 }),
            at(23, 10, 23, 18),
        ],
        [
            "a folded scalar marks the whole node",
            problem("templates", ["configfiles", 1, "content"], { line: 1, column: 8 }),
            at(25, 14, 28, 1),
        ],
        ["a block scalar with no line marks the whole node", problem("templates", ["shell_command"]), at(6, 16, 9, 1)],
        [
            "a line past the end of the block marks the whole node",
            problem("templates", ["shell_command"], { line: 9, column: 1 }),
            at(6, 16, 9, 1),
        ],
        [
            "a line just past the block's last line marks the whole node",
            problem("templates", ["shell_command"], { line: 3, column: 1 }),
            at(6, 16, 9, 1),
        ],
        ["a list index that does not exist marks the key", problem("schema", ["inputs", 5, "name"]), at(9, 1, 9, 7)],
        [
            "a missing key in a list item marks the item's first line",
            problem("schema", ["inputs", 1, "max"]),
            at(12, 5, 12, 20),
        ],
        [
            "a missing key in a mapping entry marks the entry's key",
            problem("schema", ["outputs", 0, "from_work_dir"]),
            at(16, 3, 16, 9),
        ],
        ["a collection marks its key", problem("schema", ["outputs"]), at(15, 1, 15, 8)],
        ["a path with no first segment in the document", problem("schema", ["nope", 0]), at(1, 1, 1, 22)],
        ["no path", problem("lint", null), at(1, 1, 1, 22)],
    ])("%s", (_name, given, range) => {
        expect(problemMarkers(SOURCE, [given])).toEqual([expect.objectContaining(range)]);
    });

    it("names the path in a schema message and leaves other messages alone", () => {
        const markers = problemMarkers(SOURCE, [
            problem("schema", ["inputs", 5, "name"], { message: "Field required" }),
            problem("container_allowlist", ["container"], { message: "Container 'busybox' is not allowed" }),
            problem("schema", null, { message: "set the top-level container field" }),
        ]);
        expect(markers.map((marker) => marker.message)).toEqual([
            "inputs[5].name: Field required",
            "Container 'busybox' is not allowed",
            "set the top-level container field",
        ]);
    });

    it("keeps the severity and the order", () => {
        const markers = problemMarkers(SOURCE, [
            problem("lint", null, { severity: "warning" }),
            problem("container_allowlist", ["container"]),
        ]);
        expect(markers.map((marker) => [marker.severity, marker.startLineNumber])).toEqual([
            ["warning", 1],
            ["error", 5],
        ]);
    });

    it("marks the key when it has no value yet", () => {
        // The server sends no path for an empty container, so the realistic case is another key.
        const halfTyped = "class: GalaxyUserTool\nversion:\nshell_command:";
        expect(
            problemMarkers(halfTyped, [problem("schema", ["version"]), problem("schema", ["shell_command"])]),
        ).toEqual([
            expect.objectContaining({ ...at(2, 1, 2, 8), message: "version: M" }),
            expect.objectContaining({ ...at(3, 1, 3, 14), message: "shell_command: M" }),
        ]);
    });

    it("gives an empty document a visible marker", () => {
        expect(problemMarkers("", [problem("schema", null), problem("schema", ["inputs", 0])])).toEqual([
            expect.objectContaining(at(1, 1, 1, 2)),
            expect.objectContaining(at(1, 1, 1, 2)),
        ]);
    });

    it("finds lines in a CRLF buffer", () => {
        const crlf = 'id: tool\r\nshell_command: |\r\n  echo ok\r\n  x="$(broken\r\ncontainer: busybox\r\n';
        expect(
            problemMarkers(crlf, [
                problem("templates", ["shell_command"], { line: 2, column: 4 }),
                problem("container_allowlist", ["container"]),
            ]),
        ).toEqual([expect.objectContaining(at(4, 6, 4, 14)), expect.objectContaining(at(5, 12, 5, 19))]);
    });

    it("honors an indentation indicator and keep chomping", () => {
        const indented = "shell_command: |2+\n    indented $(a\n  plain $(b\n\nid: x\n";
        expect(
            problemMarkers(indented, [
                problem("templates", ["shell_command"], { line: 1, column: 12 }),
                problem("templates", ["shell_command"], { line: 2, column: 7 }),
            ]),
        ).toEqual([expect.objectContaining(at(2, 14, 2, 17)), expect.objectContaining(at(3, 9, 3, 12))]);
    });

    it("counts a leading blank line inside a literal block", () => {
        const blank = 'shell_command: |-\n\n  echo ok\n  x="$(broken\n';
        expect(problemMarkers(blank, [problem("templates", ["shell_command"], { line: 3, column: 4 })])).toEqual([
            expect.objectContaining(at(4, 6, 4, 14)),
        ]);
    });

    it("marks the whole node of a quoted scalar", () => {
        const quoted = 'shell_command: "echo $(broken"\n';
        expect(problemMarkers(quoted, [problem("templates", ["shell_command"], { line: 1, column: 6 })])).toEqual([
            expect.objectContaining(at(1, 16, 1, 31)),
        ]);
    });

    it("does not throw on text that does not parse", () => {
        const markers = problemMarkers("inputs: [1\ncontainer: busybox\n", [
            problem("lint", null),
            problem("schema", ["inputs", 0]),
        ]);
        expect(markers).toHaveLength(2);
    });
});

describe("requestErrorMarker", () => {
    it("puts the server's message on line 1 as an error", () => {
        const message = "User is not allowed to run unprivileged tools";
        expect(requestErrorMarker(SOURCE, message)).toEqual({ message, severity: "error", ...at(1, 1, 1, 22) });
        expect(requestErrorMarker("", message)).toEqual({ message, severity: "error", ...at(1, 1, 1, 2) });
    });
});
