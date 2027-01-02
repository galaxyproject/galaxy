import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterAll, describe, expect, it } from "vitest";

import { changedFiles, findStale, judge, prune, scanSource, serialize } from "../../scripts/check-ui-legacy.mjs";

const items = (path, source) => scanSource(path, source).map(({ item }) => item);

describe("check-ui-legacy: what counts as legacy UI", () => {
    it("reads bootstrap-vue imports by name, with the first line", () => {
        const source = 'import type {\n    BCard, // a card\n    type BCol,\n    BRow as Row,\n} from "bootstrap-vue";';
        expect(scanSource("src/A.vue", source)).toEqual([
            { item: "bv:BCard", line: 1 },
            { item: "bv:BCol", line: 1 },
            { item: "bv:BRow", line: 1 },
        ]);
    });

    it("flags default, namespace and side-effect bootstrap-vue imports and direct vue-multiselect", () => {
        expect(items("src/a.ts", 'import BV from "bootstrap-vue";')).toEqual(["bv:*"]);
        expect(items("src/a.ts", 'import * as BV from "bootstrap-vue";')).toEqual(["bv:*"]);
        expect(items("src/a.ts", 'import "bootstrap-vue";')).toEqual(["bv:*"]);
        expect(items("src/a.ts", 'import Multiselect from "vue-multiselect";')).toEqual(["multiselect"]);
    });

    it("flags a default import beside named ones, and not named ones alone", () => {
        expect(items("src/a.ts", 'import BV, { BCard } from "bootstrap-vue";')).toEqual(["bv:*", "bv:BCard"]);
        expect(items("src/a.ts", 'import BV, * as All from "bootstrap-vue";')).toEqual(["bv:*"]);
        expect(items("src/a.ts", 'import type { BCard } from "bootstrap-vue";')).toEqual(["bv:BCard"]);
    });

    it("ignores commented imports, look-alike packages and strings", () => {
        const source = [
            '// import { BCard } from "bootstrap-vue";',
            'import { x } from "bootstrap-vue-next";',
            'import { y } from "not-bootstrap-vue";',
            'const note = "bootstrap-vue";',
        ].join("\n");
        expect(scanSource("src/a.ts", source)).toEqual([]);
    });

    it("reads Bootstrap component classes as whole tokens, once per family", () => {
        const source = '<template><div class="row mb-2"><div class="col-md-6 col-6 flex-row"></div></div></template>';
        expect(items("src/A.vue", source)).toEqual(["class:row", "class:col"]);
        expect(items("src/A.vue", '<div class="card-container card-list"></div>')).toEqual([]);
    });

    it("reads string literals of :class and not its identifiers", () => {
        expect(items("src/A.vue", `<div :class="{ 'list-group': open, active: row.selected }"></div>`)).toEqual([
            "class:list-group",
        ]);
        expect(items("src/A.vue", '<div :class="[row, card]"></div>')).toEqual([]);
    });

    it("leaves galaxy-ui to its own classes", () => {
        expect(items("packages/ui/src/GTab.vue", '<div class="card"></div>')).toEqual([]);
    });
});

describe("check-ui-legacy: the list", () => {
    const uses = [
        { path: "src/Changed.vue", item: "bv:BCard", line: 3 },
        { path: "src/Untouched.vue", item: "bv:BRow", line: 5 },
        { path: "src/Listed.vue", item: "class:row", line: 7 },
    ];
    const list = { "src/Listed.vue": ["class:row"] };

    it("fails on an unlisted use in a changed file and only warns in an untouched one", () => {
        const { failed, warned } = judge(uses, list, new Set(["src/Changed.vue"]));
        expect(failed.map(({ path }) => path)).toEqual(["src/Changed.vue"]);
        expect(warned.map(({ path }) => path)).toEqual(["src/Untouched.vue"]);
    });

    it("fails on every unlisted use when there is no base to diff against", () => {
        expect(judge(uses, list, null).failed).toHaveLength(2);
    });

    it("lets a listed use through, even in a changed file", () => {
        const { failed, warned, stale } = judge([uses[2]], list, new Set(["src/Listed.vue"]));
        expect([failed, warned, stale]).toEqual([[], [], []]);
    });

    it("fails on a stale entry only in a changed file", () => {
        const gone = { "src/Gone.vue": ["bv:BCard"], "src/Other.vue": ["bv:BCol"] };
        expect(judge([], gone, new Set(["src/Gone.vue"])).stale).toEqual([{ path: "src/Gone.vue", item: "bv:BCard" }]);
        expect(judge([], gone, new Set()).stale).toEqual([]);
        expect(judge([], gone, null).stale).toHaveLength(2);
    });

    it("checks every entry for staleness when the list itself is touched", () => {
        const gone = { "src/Gone.vue": ["bv:BCard"], "src/Other.vue": ["bv:BCol"] };
        expect(judge([], gone, new Set(["scripts/ui-legacy-list.json"])).stale).toHaveLength(2);
    });

    it("prunes stale entries and never adds one", () => {
        const current = { "src/Listed.vue": ["bv:BCard", "class:row"], "src/Gone.vue": ["bv:BCol"] };
        const used = [
            { path: "src/Listed.vue", item: "class:row", line: 1 },
            { path: "src/New.vue", item: "bv:BRow", line: 1 },
        ];
        expect(findStale(used, current)).toHaveLength(2);
        expect(prune(used, current)).toEqual({ "src/Listed.vue": ["class:row"] });
    });

    it("writes one sorted line per file", () => {
        expect(serialize({ "src/b.vue": ["class:row", "bv:BCard"], "src/a.vue": ["multiselect"] })).toBe(
            '{\n  "src/a.vue": ["multiselect"],\n  "src/b.vue": ["bv:BCard", "class:row"]\n}\n',
        );
    });
});

describe("check-ui-legacy: the touched files", () => {
    const repo = mkdtempSync(join(tmpdir(), "ui-legacy-"));
    const client = join(repo, "client");
    // An empty global config keeps the user's commit signing and hooks out of the scratch repo.
    const env = { ...process.env, GIT_CONFIG_GLOBAL: "/dev/null", GIT_CONFIG_SYSTEM: "/dev/null" };
    const git = (...args) =>
        execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@t", ...args], { cwd: repo, env });

    afterAll(() => rmSync(repo, { recursive: true, force: true }));

    it("lists committed and uncommitted changes under client/ as paths relative to it", () => {
        mkdirSync(join(client, "src"), { recursive: true });
        mkdirSync(join(client, "scripts"));
        for (const path of ["client/src/Kept.vue", "client/src/Edited.vue", "client/scripts/list.json", "docs.md"]) {
            writeFileSync(join(repo, path), "a\n");
        }
        git("init", "-q");
        git("add", ".");
        git("commit", "-q", "-m", "base");
        writeFileSync(join(repo, "client/src/Edited.vue"), "b\n");
        git("commit", "-q", "-am", "committed edit");
        writeFileSync(join(repo, "client/scripts/list.json"), "b\n");
        writeFileSync(join(repo, "docs.md"), "b\n");

        const changed = changedFiles("HEAD~1", client);
        expect([...changed].sort()).toEqual(["scripts/list.json", "src/Edited.vue"]);
        expect(changedFiles("HEAD", client)).toEqual(new Set(["scripts/list.json"]));
    });
});
