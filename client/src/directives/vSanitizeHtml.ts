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
    bind(el, binding) {
        render(el, binding);
    },
    update(el, binding) {
        // Like v-html, only touch the DOM when the content changes, so code that
        // decorates the rendered nodes after mount is not undone on every re-render.
        if (binding.value !== binding.oldValue) {
            render(el, binding);
        }
    },
    unbind(el, _binding, _vnode, _oldVnode, isDestroy?: boolean) {
        // Vue reuses an element across v-if/v-else branches; v-html clears its
        // markup in that case, so do the same. Elements being destroyed keep it
        // so leave transitions still show their content.
        if (!isDestroy) {
            el.innerHTML = "";
        }
    },
};

export default vSanitizeHtml;
