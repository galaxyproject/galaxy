import type { components } from "@/api/schema";

type HistoryJanitorContent = components["schemas"]["HistoryJanitorNotificationContent"];

/** The title of a history janitor notification, which carries no subject of its own. */
export function historyJanitorTitle(content: HistoryJanitorContent): string {
    const count = content.histories.length;
    const noun = count === 1 ? "history" : "histories";
    switch (content.kind) {
        case "notice":
            return `${count} stale ${noun} to tidy up`;
        case "warning":
            return `${count} ${noun} scheduled for deletion`;
        case "reminder":
            return `Reminder: ${count} ${noun} scheduled for deletion`;
        case "deleted":
            return `${count} stale ${noun} deleted`;
        default:
            return `${count} stale ${noun}`;
    }
}
