// Stories are as strict as the unit tests (tests/vitest/setup.ts) about the console:
// a Vue or Vue Router warning, or anything else logged as a warning or an error,
// fails the story. A play that provokes a message on purpose spies on that console
// method and asserts the message, which also keeps it from being reported here.
import { isEnabledCompatDeprecation } from "@tests/vitest/vueWarnings";

const METHODS = ["warn", "error"] as const;

const messages: string[] = [];

// Installed once for the whole page, not per story: restoring a story's spy puts back
// the method the story spied on, which has to be this one and not a stale copy.
for (const method of METHODS) {
    const original = console[method];
    console[method] = (...args: unknown[]) => {
        const message = args.map(String).join(" ");
        if (method === "warn" && isEnabledCompatDeprecation(message)) {
            return;
        }
        messages.push(`console.${method}: ${message}`);
        original(...args);
    };
}

/** Clears messages left over from an earlier story. */
export function resetConsoleMessages() {
    messages.splice(0);
}

/** Fails the story if it logged a warning or an error. */
export function failOnConsoleMessages() {
    const logged = messages.splice(0);
    if (logged.length) {
        throw new Error(`The story logged to the console:\n${logged.join("\n")}`);
    }
}
