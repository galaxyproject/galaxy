// @vitest-environment node
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { createServer, loadConfigFromFile } from "vite";
import { afterAll, beforeAll, describe, expect, it } from "vitest";

import { templateWhitespace, whitespaceAwareCompiler } from "../../vite-vue-whitespace.js";

const clientDir = resolve(dirname(fileURLToPath(import.meta.url)), "../..");
const galaxyUiFile = resolve(clientDir, "packages/ui/src/components/GExample.vue");
const clientFile = resolve(clientDir, "src/components/Example.vue");

// Two elements split by a line break: "preserve" renders a space between them, "condense" drops it.
const SFC = `<script setup lang="ts">
const two = "two";
</script>

<template>
    <span>
        <b>one</b>
        <i>{{ two }}</i>
    </span>
</template>
`;

// The template options vite.config.mjs passes besides whitespace.
const compilerOptions = { comments: false, compatConfig: { MODE: 3 } };

// Compiles like @vitejs/plugin-vue: the template AST from parse() is reused by the compile step.
function compileLikePluginVue(source, filename) {
    const { descriptor } = whitespaceAwareCompiler.parse(source, { filename, templateParseOptions: compilerOptions });
    return whitespaceAwareCompiler.compileTemplate({
        source: descriptor.template.content,
        ast: descriptor.template.ast,
        filename,
        id: "test",
        compilerOptions,
    }).code;
}

// Compiles like a production build, which inlines the template into <script setup>.
function compileInlineLikePluginVue(source, filename) {
    const { descriptor } = whitespaceAwareCompiler.parse(source, { filename, templateParseOptions: compilerOptions });
    return whitespaceAwareCompiler.compileScript(descriptor, {
        id: "test",
        inlineTemplate: true,
        templateOptions: { compilerOptions },
    }).content;
}

describe("templateWhitespace", () => {
    it("condenses galaxy-ui and preserves the rest of the client", () => {
        expect(templateWhitespace(galaxyUiFile)).toBe("condense");
        expect(templateWhitespace(clientFile)).toBe("preserve");
        expect(templateWhitespace(resolve(clientDir, "packages/ui-other/src/X.vue"))).toBe("preserve");
    });
});

describe("whitespaceAwareCompiler", () => {
    it.each([
        ["template module", compileLikePluginVue],
        ["inline template", compileInlineLikePluginVue],
    ])("drops line-break whitespace between galaxy-ui elements (%s)", (_name, compile) => {
        expect(compile(SFC, galaxyUiFile)).not.toContain("createTextVNode");
        expect(compile(SFC, clientFile)).toContain("createTextVNode");
    });

    // These label inline text, where a stray space shows next to the label: the only text nodes
    // are the explicit {{ " " }} ones (GButton's, after the loading spinner).
    it.each([
        ["GButton.vue", 1],
        ["GLink.vue", 0],
    ])("renders only the explicit space as a text node in %s", (name, explicitSpaces) => {
        const filename = resolve(clientDir, "packages/ui/src/components", name);
        const code = compileLikePluginVue(readFileSync(filename, "utf-8"), filename);
        expect(code.match(/_createTextVNode\(/g) ?? []).toHaveLength(explicitSpaces);
        expect(code.match(/_createTextVNode\(_toDisplayString\(" "\)/g) ?? []).toHaveLength(explicitSpaces);
    });
});

// The wrapper only matters if vite.config.mjs hands it to @vitejs/plugin-vue and plugin-vue uses it, so run the
// config's own vue plugin in a real dev server. The other plugins (build metadata, Galaxy proxy) are left out.
describe("vite.config.mjs", () => {
    let server;

    beforeAll(async () => {
        const { config } = await loadConfigFromFile(
            { command: "serve", mode: "development" },
            "vite.config.mjs",
            clientDir,
        );
        server = await createServer({
            configFile: false,
            root: clientDir,
            appType: "custom",
            logLevel: "silent",
            resolve: config.resolve,
            plugins: config.plugins.flat().filter((plugin) => plugin?.name === "vite:vue"),
            // Transform only: no watcher, and no stylesheet or dependency work.
            server: { middlewareMode: true, hmr: false, watch: null, preTransformRequests: false },
            css: { postcss: { plugins: [] } },
            optimizeDeps: { noDiscovery: true, include: [] },
        });
    });

    afterAll(() => server.close());

    it("condenses galaxy-ui templates and preserves the rest of the client", async () => {
        const galaxyUi = await server.transformRequest("/packages/ui/src/components/GLink.vue");
        // Outside galaxy-ui, whose two elements split by a line break keep the space between them.
        const app = await server.transformRequest("/tests/vitest/fixtures/WhitespaceExample.vue");

        expect(galaxyUi.code).not.toContain("createTextVNode");
        expect(app.code).toContain("createTextVNode");
    }, 30000);
});
