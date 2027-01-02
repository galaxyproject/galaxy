// Storybook's service worker is as strict as the unit test server: a request that no
// story handler answers gets Galaxy's 500, and the story fails afterwards. That covers
// every fetch and XMLHttpRequest, to any host, and anything else under /api/. The page's
// own modules, fonts and images load normally.
import { http as rawHttp } from "msw";
import { setupWorker } from "msw/browser";

import { missingHandlerResponse } from "@/api/client/__mocks__/http";

import { requestsSettled, sendingStory, startStoryRequests } from "./storyRequests";

const unmockedRequests: string[] = [];

/** Storybook fetches its list of stories again when a story file changes. */
const isStoryIndex = (url: string) => url === new URL("index.json", window.location.href).href;

const unmockedFallback = rawHttp.all("*", ({ request }) => {
    const { origin, pathname } = new URL(request.url);
    const story = sendingStory(request);
    if ((story === null && !pathname.startsWith("/api/")) || isStoryIndex(request.url)) {
        return;
    }
    const path = origin === window.location.origin ? pathname : `${origin}${pathname}`;
    const unmocked = `${request.method} ${path}${story ? ` (sent by ${story})` : ""}`;
    unmockedRequests.push(unmocked);
    // Logged as well, because Storybook skips afterEach when a play fails.
    console.error(`Unmocked request: ${unmocked}`);
    return missingHandlerResponse(request, "Add a handler for it to the story's `parameters.msw.handlers`.");
});

/** Starts the worker for `mswLoader()`. resetHandlers() between stories keeps the fallback. */
export async function setupStoryWorker() {
    const worker = setupWorker(unmockedFallback);
    await worker.start({ quiet: true, onUnhandledRequest: "bypass" });
    return worker;
}

/** Forgets requests left over from an earlier story, including any never answered. */
export function resetRequests(storyId: string) {
    startStoryRequests(storyId);
    unmockedRequests.splice(0);
}

/** Fails the story if a request was made that no handler answered. */
export async function failOnUnmockedRequests() {
    await requestsSettled();
    const unmocked = unmockedRequests.splice(0);
    if (unmocked.length) {
        throw new Error(
            `Unmocked requests:\n${unmocked.join("\n")}\n` +
                "Add handlers to the story's parameters.msw.handlers. If the story never makes one of these " +
                "requests, an earlier story in the same file left a timer running that did.",
        );
    }
}
