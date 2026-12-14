import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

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

// Compiles like @vitejs/plugin-vue: the template AST from parse() is reused by the compile step.
function compileLikePluginVue(source, filename) {
    const { descriptor } = whitespaceAwareCompiler.parse(source, { filename, templateParseOptions: {} });
    return whitespaceAwareCompiler.compileTemplate({
        source: descriptor.template.content,
        ast: descriptor.template.ast,
        filename,
        id: "test",
        compilerOptions: {},
    }).code;
}

// Compiles like a production build, which inlines the template into <script setup>.
function compileInlineLikePluginVue(source, filename) {
    const { descriptor } = whitespaceAwareCompiler.parse(source, { filename, templateParseOptions: {} });
    return whitespaceAwareCompiler.compileScript(descriptor, {
        id: "test",
        inlineTemplate: true,
        templateOptions: { compilerOptions: {} },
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
});
