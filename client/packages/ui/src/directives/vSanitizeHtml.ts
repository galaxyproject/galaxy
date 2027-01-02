/**
 * Renders an HTML string into an element after cleaning it with DOMPurify.
 * Use this instead of `v-html` wherever markup is genuinely needed; plain
 * text belongs in `{{ }}` interpolation.
 *
 * The argument picks the profile (see sanitizeHtml.ts):
 *   v-sanitize-html="html"          -> `default` profile
 *   v-sanitize-html:links="html"    -> `links` profile
 *   v-sanitize-html:peek="html"     -> `peek` profile
 *   v-sanitize-html:text="html"     -> `text` profile
 *
 * The element is marked with `data-rendered-html`, so styles can tell written
 * content from the interface around it.
 */

import type { DirectiveBinding, ObjectDirective } from "vue";

import { sanitizeHtml, type SanitizeHtmlProfile } from "./sanitizeHtml";

export type SanitizeHtmlBinding = string | null | undefined;

function toHtml(value: unknown): string {
    if (value === null || value === undefined) {
        return "";
    }
    if (typeof value === "string") {
        return value;
    }
    // Coercing would show "[object Object]" or a comma-joined array, so the
    // caller has to build the string it wants rendered.
    console.warn("v-sanitize-html expects a string, got:", value);
    return "";
}

function render(el: HTMLElement, binding: DirectiveBinding<SanitizeHtmlBinding>) {
    const profile = (binding.arg ?? "default") as SanitizeHtmlProfile;
    el.innerHTML = sanitizeHtml(toHtml(binding.value), profile);
}

export const vSanitizeHtml: ObjectDirective<HTMLElement, SanitizeHtmlBinding> = {
    beforeMount(el, binding) {
        el.setAttribute("data-rendered-html", "");
        render(el, binding);
    },
    beforeUpdate(el, binding) {
        // Like v-html, only touch the DOM when the content changes, so code that
        // decorates the rendered nodes after mount is not undone on every re-render.
        if (binding.value !== binding.oldValue) {
            render(el, binding);
        }
    },
    // No unmount cleanup: Vue 3 doesn't reuse an element across v-if/v-else
    // branches, and an element being removed keeps its markup so leave
    // transitions still show it.
};
