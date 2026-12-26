import { describe, expect, it } from "vitest";

import { toParameterValue } from "./requestState";

describe("toParameterValue", () => {
    it.each([
        ["text", 5, "5"],
        ["text", ["a", 5], ["a", "5"]],
        ["select", 5, "5"],
        ["boolean", "yes", true],
        ["boolean", 1, true],
        ["boolean", 0, false],
        ["boolean", "false", false],
        ["integer", "5", "5"],
        ["text", null, null],
        ["boolean", "", ""],
    ] as const)("converts a %s value %j to %j", (type, value, expected) => {
        expect(toParameterValue(type, value)).toEqual(expected);
    });
});
