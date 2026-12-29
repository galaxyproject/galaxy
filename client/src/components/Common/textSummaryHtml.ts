import purify from "dompurify";

type Purifier = ReturnType<typeof purify>;

const REQUIRED_REL = ["noopener", "noreferrer"];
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
                const rel = new Set((node.getAttribute("rel") || "").split(/\s+/).filter(Boolean));
                REQUIRED_REL.forEach((value) => rel.add(value));
                node.setAttribute("rel", Array.from(rel).join(" "));
            }
        });
    }
    return summaryPurifier;
}

/**
 * Clean the HTML of a summarized description. Links keep their `target`, and
 * a target that opens a new window also gets `rel="noopener noreferrer"`.
 */
export function sanitizeSummaryHtml(html: string): string {
    return getSummaryPurifier().sanitize(html, {
        USE_PROFILES: { html: true },
        FORBID_TAGS: ["style", "form", "input", "button", "textarea", "select"],
        // A summary is inline text: it keeps its formatting tags and leaves layout to the page.
        FORBID_ATTR: ["style", "class", "id"],
        ADD_ATTR: ["target"],
    });
}
