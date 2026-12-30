/**
 * DOMPurify profiles shared by the `v-sanitize-html` directive and any code that
 * needs a cleaned HTML string directly.
 *
 * Profiles:
 *   default  -- DOMPurify's HTML profile (no SVG/MathML), without <style>
 *               or form controls.
 *   links    -- default, plus `target` is kept; a target that opens a new
 *               window also gets `rel="noopener noreferrer"`.
 *   markdown -- links, plus what Galaxy markdown renders: KaTeX's SVG and
 *               MathML, the gxhelp:/gxstatic:/gxdatasetasimage: URIs that
 *               useGxUris and the help popovers rewrite after render, and the
 *               buttons the authoring help adds.
 *   peek     -- what a dataset peek needs: table, preformatted and plain text
 *               markup with the table layout attributes. No links, images,
 *               media, styles, classes, ids or data attributes.
 *   text     -- text formatting, lists, plain tables and links (`href`,
 *               `title`, `target`) for summarized descriptions; every other
 *               tag and attribute is removed and the text inside stays. A
 *               target that opens a new window gets `rel="noopener noreferrer"`.
 */

import purify, { type Config, type DOMPurify } from "dompurify";

export type SanitizeHtmlProfile = "default" | "links" | "markdown" | "peek" | "text";

// Rendered content never needs these: a <style> element restyles the whole
// page, and form controls belong in Galaxy's own components.
const FORM_TAGS = ["form", "input", "button", "textarea", "select"];

const HTML_ONLY: Config = { USE_PROFILES: { html: true }, FORBID_TAGS: ["style", ...FORM_TAGS] };

// DOMPurify's default URI allow-list with Galaxy's internal schemes added.
const GALAXY_URI_REGEXP =
    /^(?:(?:(?:f|ht)tps?|mailto|tel|callto|sms|cid|xmpp|matrix|gxhelp|gxstatic|gxdatasetasimage):|[^a-z]|[a-z+.-]+(?:[^a-z+.\-:]|$))/i;

// A peek is a small table, or preformatted text, that the server generates. For
// some datatypes it holds the start of the file as it is, so tags in that text
// are removed and their text is kept, as the browser showed it before.
const PEEK_CONFIG: Config = {
    ALLOWED_TAGS: [
        ...["table", "thead", "tbody", "tfoot", "tr", "th", "td", "caption", "colgroup", "col"],
        ...["pre", "br", "p", "div", "span", "b", "i", "em", "strong"],
    ],
    ALLOWED_ATTR: ["colspan", "rowspan", "cellspacing", "cellpadding", "border", "align", "bgcolor"],
    ALLOW_DATA_ATTR: false,
    ALLOW_ARIA_ATTR: false,
};

// A summary is text inside a card or a header: it keeps formatting and links.
const TEXT_CONFIG: Config = {
    ALLOWED_TAGS: [
        ...["a", "abbr", "acronym", "b", "big", "cite", "code", "del", "dfn", "em", "font", "i", "ins"],
        ...["kbd", "q", "s", "samp", "small", "span", "strike", "strong", "sub", "sup", "tt", "u", "var"],
        ...["blockquote", "br", "center", "div", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "p", "pre"],
        ...["dd", "dl", "dt", "li", "ol", "ul"],
        ...["caption", "table", "tbody", "td", "tfoot", "th", "thead", "tr"],
    ],
    ALLOWED_ATTR: ["href", "title", "target"],
    ALLOW_DATA_ATTR: false,
    ALLOW_ARIA_ATTR: false,
};

export const PROFILE_CONFIGS: Record<SanitizeHtmlProfile, Config> = {
    default: HTML_ONLY,
    links: { ...HTML_ONLY, ADD_ATTR: ["target"] },
    markdown: {
        USE_PROFILES: { html: true, svg: true, mathMl: true },
        FORBID_TAGS: ["style"],
        // KaTeX wraps its MathML in <semantics> with the TeX source in <annotation>
        ADD_TAGS: ["semantics", "annotation"],
        ADD_ATTR: ["target"],
        ALLOWED_URI_REGEXP: GALAXY_URI_REGEXP,
    },
    peek: PEEK_CONFIG,
    text: TEXT_CONFIG,
};

// The profiles that keep `target` and so need the rel hook.
const TARGET_PROFILES: SanitizeHtmlProfile[] = ["links", "markdown", "text"];

const REQUIRED_REL = ["noopener", "noreferrer"];
// These navigate a window that already exists, so there is no new opener to cut off.
const SAME_WINDOW_TARGETS = ["_self", "_top", "_parent"];

// Hooks are registered per DOMPurify instance, so the profiles that keep
// `target` get their own instance -- otherwise the rel hook would also run for
// every other `purify.sanitize` caller in the client.
let targetPurifier: DOMPurify | null = null;

function getTargetPurifier(): DOMPurify {
    if (!targetPurifier) {
        targetPurifier = purify(window);
        targetPurifier.addHook("afterSanitizeAttributes", (node) => {
            const element = node as Element;
            const target = node.nodeType === Node.ELEMENT_NODE ? element.getAttribute("target")?.toLowerCase() : null;
            if (target && !SAME_WINDOW_TARGETS.includes(target)) {
                const rel = new Set((element.getAttribute("rel") || "").split(/\s+/).filter(Boolean));
                REQUIRED_REL.forEach((value) => rel.add(value));
                element.setAttribute("rel", Array.from(rel).join(" "));
            }
        });
    }
    return targetPurifier;
}

/** Clean an HTML string with the named profile; the result can be assigned to `innerHTML`. */
export function sanitizeHtml(html: string | null | undefined, profile: SanitizeHtmlProfile = "default"): string {
    const config = PROFILE_CONFIGS[profile];
    if (!config) {
        throw new Error(`Unknown v-sanitize-html profile: ${profile}`);
    }
    const purifier = TARGET_PROFILES.includes(profile) ? getTargetPurifier() : purify;
    return purifier.sanitize(html ?? "", config);
}
