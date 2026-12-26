import { dirname, isAbsolute, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import * as compilerSfc from "@vue/compiler-sfc";

const GALAXY_UI_DIR = resolve(dirname(fileURLToPath(import.meta.url)), "packages/ui");

/**
 * Template whitespace mode for a .vue file. galaxy-ui uses Vue's default "condense", which the Tool Shed
 * frontend compiles it with too. The rest of the client keeps "preserve", the vue-loader default its templates
 * were written against.
 */
export function templateWhitespace(filename) {
    const path = relative(GALAXY_UI_DIR, filename ?? "");
    return path && !path.startsWith("..") && !isAbsolute(path) ? "condense" : "preserve";
}

function withWhitespace(compilerOptions, filename) {
    return { ...compilerOptions, whitespace: templateWhitespace(filename) };
}

/**
 * `@vue/compiler-sfc` with the template whitespace mode picked per file, for @vitejs/plugin-vue's `compiler`
 * option. plugin-vue compiles the template AST parse() built, so the mode goes to parse() as well as to the
 * template compile, standalone or inlined into <script setup> by production builds.
 */
export const whitespaceAwareCompiler = {
    ...compilerSfc,
    parse(source, options = {}) {
        return compilerSfc.parse(source, {
            ...options,
            templateParseOptions: withWhitespace(options.templateParseOptions, options.filename),
        });
    },
    compileTemplate(options) {
        return compilerSfc.compileTemplate({
            ...options,
            compilerOptions: withWhitespace(options.compilerOptions, options.filename),
        });
    },
    compileScript(descriptor, options) {
        const templateOptions = options.templateOptions && {
            ...options.templateOptions,
            compilerOptions: withWhitespace(options.templateOptions.compilerOptions, descriptor.filename),
        };
        return compilerSfc.compileScript(descriptor, { ...options, templateOptions });
    },
};
