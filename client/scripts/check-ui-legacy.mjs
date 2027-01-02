#!/usr/bin/env node
// Keeps legacy UI from spreading. ui-legacy-list.json lists every current use as {"path": ["item", ...]}, with items
//   bv:<Name>        a name imported from bootstrap-vue (bv:* for a default, namespace or side-effect import)
//   class:<family>   a Bootstrap component class (card, row, col, nav, ...) in class="..." or a string of :class="..."
//   multiselect      a direct vue-multiselect import
// A use that is not on the list fails in the files a change touches and only warns elsewhere; a listed use that is
// gone (stale) fails in touched files too, so the list only shrinks. The touched files are `git diff` of the working
// tree against --changed-from <ref>; without it every file counts, and so does every stale entry when the list itself
// is touched. --update prunes stale entries and never adds one. If a use
// cannot be avoided, add it to the list by hand and say why in the PR. Not seen: classes built in script, unquoted
// :class keys, dynamic imports after other code, and src/legacy, src/nls and test files.
//   node scripts/check-ui-legacy.mjs [--changed-from <git ref>] [--update]
import { execFileSync } from "node:child_process";
import { readdirSync, readFileSync, realpathSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const ROOTS = ["src", "packages/ui/src"];
const SOURCE = /\.(?:vue|[cm]?[jt]sx?)$/;
const SKIPPED = /(?:^|\/)(?:node_modules|dist|__tests__|tests)\/|\.(?:test|spec)\.|^src\/(?:legacy|nls)\//;
const LIST_FILE = "scripts/ui-legacy-list.json";
const LIST_PATH = join(import.meta.dirname, "ui-legacy-list.json");
const HINT =
    "Use a G* component (@/components/BaseComponents, @galaxyproject/galaxy-ui); FormSelect, SelectionField or SingleItemSelector instead of vue-multiselect.";

const FAMILIES = {
    card: /^card(?:-(?:body|header|footer|title|subtitle|text|link|img(?:-top|-bottom|-overlay)?|group|deck|columns))?$/,
    "list-group": /^list-group(?:-(?:item|item-action|flush|horizontal(?:-[a-z]+)?))?$/,
    "input-group": /^input-group(?:-(?:prepend|append|text|sm|lg))?$/,
    "form-group": /^form-group$/,
    "col-form-label": /^col-form-label(?:-sm|-lg)?$/,
    nav: /^nav-(?:tabs|pills|item|link)$/,
    breadcrumb: /^breadcrumb(?:-item)?$/,
    "embed-responsive": /^embed-responsive(?:-[a-z0-9-]+)?$/,
    row: /^row$/,
    col: /^col(?:-(?:sm|md|lg|xl))?(?:-(?:auto|\d{1,2}))?$/,
    container: /^container(?:-(?:fluid|sm|md|lg|xl))?$/,
};
// Line-anchored so that a commented-out import does not count.
const IMPORT =
    /^[ \t]*(?:import|export)\b([^;'"`]*?)(?:\bfrom\b)?\s*["'](bootstrap-vue|vue-multiselect)(?:\/[^"']*)?["']/gm;
const CLASS_ATTRIBUTE = /(?<![\w@.:-])(:?)class\s*=\s*(?:"([^"]*)"|'([^']*)')/g;

const key = (path, item) => `${path}::${item}`;

function importedNames(source) {
    const clause = source.replace(/\/\/.*|\/\*[\s\S]*?\*\//g, "");
    const braces = clause.match(/\{([^}]*)\}/);
    // A default, namespace or side-effect import, alone or beside the braces, takes the whole package.
    const outside = clause.replace(/\{[^}]*\}/, "").replace(/^\s*type\b/, "");
    const names = braces
        ? braces[1]
              .split(",")
              .map((part) =>
                  part
                      .trim()
                      .replace(/^type\s+/, "")
                      .split(/\s+as\s+/)[0]
                      .trim(),
              )
              .filter(Boolean)
        : [];
    return !braces || outside.replace(/,/g, "").trim() ? ["*", ...names] : names;
}

/** The uses in one file, first line per item: [{ item, line }]. `path` is relative to client/. */
export function scanSource(path, source) {
    const found = new Map();
    const add = (item, index) => found.has(item) || found.set(item, source.slice(0, index).split("\n").length);
    for (const match of source.matchAll(IMPORT)) {
        const names = match[2] === "vue-multiselect" ? ["multiselect"] : importedNames(match[1]).map((n) => `bv:${n}`);
        names.forEach((item) => add(item, match.index));
    }
    // galaxy-ui implements these classes itself.
    for (const match of path.startsWith("packages/ui/") ? [] : source.matchAll(CLASS_ATTRIBUTE)) {
        const value = match[2] ?? match[3];
        const text = match[1] ? [...value.matchAll(/(['"`])(.*?)\1/g)].map((s) => s[2]).join(" ") : value;
        for (const token of text.split(/\s+/)) {
            const family = Object.keys(FAMILIES).find((name) => FAMILIES[name].test(token));
            if (family) {
                add(`class:${family}`, match.index);
            }
        }
    }
    return [...found].map(([item, line]) => ({ item, line }));
}

/** Every use under client/: [{ path, item, line }]. */
export function scanClient(client) {
    const uses = [];
    for (const root of ROOTS) {
        for (const file of readdirSync(join(client, root), { recursive: true })) {
            const path = `${root}/${file}`;
            if (SOURCE.test(path) && !SKIPPED.test(path)) {
                for (const use of scanSource(path, readFileSync(join(client, path), "utf8"))) {
                    uses.push({ path, ...use });
                }
            }
        }
    }
    return uses;
}

/** List entries whose use is gone: [{ path, item }]. */
export function findStale(uses, list) {
    const used = new Set(uses.map(({ path, item }) => key(path, item)));
    return Object.entries(list).flatMap(([path, items]) =>
        items.filter((item) => !used.has(key(path, item))).map((item) => ({ path, item })),
    );
}

/** What fails and what only warns; `changed` is the Set of touched files, or null for all. */
export function judge(uses, list, changed) {
    const touched = ({ path }) => !changed || changed.has(path);
    // Editing the list itself checks every entry, so it cannot grow without a use behind it.
    const listEdited = !changed || changed.has(LIST_FILE);
    const added = uses.filter(({ path, item }) => !list[path]?.includes(item));
    return {
        failed: added.filter(touched),
        warned: added.filter((use) => !touched(use)),
        stale: findStale(uses, list).filter((entry) => listEdited || touched(entry)),
    };
}

/** The files `git diff` shows between `ref` and the working tree, relative to `cwd`: a Set of paths. */
export function changedFiles(ref, cwd) {
    const diff = ["diff", "--name-only", "--no-renames", "--relative", ref, "--", "."];
    return new Set(execFileSync("git", diff, { cwd, encoding: "utf8" }).split("\n").filter(Boolean));
}

/** The list without its stale entries. */
export function prune(uses, list) {
    const stale = new Set(findStale(uses, list).map(({ path, item }) => key(path, item)));
    const kept = Object.entries(list).map(([path, items]) => [
        path,
        items.filter((item) => !stale.has(key(path, item))),
    ]);
    return Object.fromEntries(kept.filter(([, items]) => items.length));
}

/** One line per file, sorted. */
export function serialize(list) {
    const lines = Object.keys(list)
        .sort()
        .map(
            (path) =>
                `  ${JSON.stringify(path)}: [${[...list[path]]
                    .sort()
                    .map((i) => JSON.stringify(i))
                    .join(", ")}]`,
        );
    return `{\n${lines.join(",\n")}\n}\n`;
}

function main() {
    const args = process.argv.slice(2);
    const client = join(import.meta.dirname, "..");
    const list = JSON.parse(readFileSync(LIST_PATH, "utf8"));
    const uses = scanClient(client);
    if (args.includes("--update")) {
        const stale = findStale(uses, list);
        writeFileSync(LIST_PATH, serialize(prune(uses, list)));
        console.log(`Removed ${stale.length} stale entries.`);
        return;
    }
    let changed = null;
    if (args.includes("--changed-from")) {
        changed = changedFiles(args[args.indexOf("--changed-from") + 1], client);
    }
    const { failed, warned, stale } = judge(uses, list, changed);
    for (const { path, line, item } of warned) {
        console.log(`warning: ${path}:${line}: ${item} is not on the list (already on the base branch)`);
    }
    if (stale.length) {
        console.error("Stale entries, the use is gone (prune: node scripts/check-ui-legacy.mjs --update):");
        stale.forEach(({ path, item }) => console.error(`  ${path}: ${item}`));
    }
    if (failed.length) {
        console.error("New legacy UI use, not on scripts/ui-legacy-list.json:");
        failed.forEach(({ path, line, item }) => console.error(`  ${path}:${line}: ${item}`));
        console.error(`${HINT}\nIf it cannot be avoided, add it to the list by hand and say why in the PR.`);
    }
    process.exitCode = failed.length || stale.length ? 1 : 0;
}

// Resolve symlinks and relative paths, so `node scripts/check-ui-legacy.mjs` and a linked path both run it.
if (process.argv[1] && realpathSync(process.argv[1]) === import.meta.filename) {
    main();
}
