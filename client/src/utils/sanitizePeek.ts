import DOMPurify from "dompurify";

/**
 * A dataset peek is a small table, or preformatted text, that the server generates. For some datatypes it holds
 * the start of the file as it is, so only table and plain text markup is kept: no links, images, media, styles,
 * classes or ids.
 */
const PEEK_OPTIONS = {
    ALLOWED_TAGS: [
        "table",
        "thead",
        "tbody",
        "tfoot",
        "tr",
        "th",
        "td",
        "caption",
        "colgroup",
        "col",
        "pre",
        "br",
        "p",
        "div",
        "span",
        "b",
        "i",
        "em",
        "strong",
    ],
    ALLOWED_ATTR: ["colspan", "rowspan", "cellspacing", "cellpadding", "border", "align", "bgcolor"],
    ALLOW_DATA_ATTR: false,
    ALLOW_ARIA_ATTR: false,
};

export function sanitizePeek(peek?: string | null): string {
    return DOMPurify.sanitize(peek ?? "", PEEK_OPTIONS);
}
