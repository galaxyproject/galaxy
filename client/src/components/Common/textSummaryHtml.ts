import purify from "dompurify";

type Purifier = ReturnType<typeof purify>;

// These navigate a window that already exists, so there is no new opener to cut off.
const SAME_WINDOW_TARGETS = ["_self", "_top", "_parent"];

// Hooks are registered per DOMPurify instance, so the summary gets its own:
// the rel hook stays away from every other `sanitize` caller in the client.
let summaryPurifier: Purifier | null = null;

function getSummaryPurifier(): Purifier {
    if (!summaryPurifier) {
        summaryPurifier = purify(window);
        summaryPurifier.addHook("afterSanitizeAttributes", (node) => {
            const target = node.getAttribute?.("target")?.toLowerCase();
            if (target && !SAME_WINDOW_TARGETS.includes(target)) {
                node.setAttribute("rel", "noopener noreferrer");
            }
        });
    }
    return summaryPurifier;
}

// A summary is text inside a card or a header: it keeps formatting and links.
// Everything else is removed, and the text inside a removed tag stays.
const SUMMARY_TAGS = [
    ...["a", "abbr", "acronym", "b", "big", "cite", "code", "del", "dfn", "em", "font", "i", "ins", "kbd", "q", "s"],
    ...["samp", "small", "span", "strike", "strong", "sub", "sup", "tt", "u", "var"],
    ...["blockquote", "br", "center", "div", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "p", "pre"],
    ...["dd", "dl", "dt", "li", "ol", "ul"],
    ...["caption", "table", "tbody", "td", "tfoot", "th", "thead", "tr"],
];
const SUMMARY_ATTRIBUTES = ["href", "title", "target"];

/**
 * Clean the HTML of a summarized description. Links keep their `target`, and
 * a target that opens a new window also gets `rel="noopener noreferrer"`.
 */
export function sanitizeSummaryHtml(html: string): string {
    return getSummaryPurifier().sanitize(html, {
        ALLOWED_TAGS: SUMMARY_TAGS,
        ALLOWED_ATTR: SUMMARY_ATTRIBUTES,
        ALLOW_DATA_ATTR: false,
        ALLOW_ARIA_ATTR: false,
    });
}
