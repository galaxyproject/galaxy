// Marks every fetch and XMLHttpRequest with the story that was running when it was sent.
// The service worker also sees the page load its own modules, fonts and images, and MSW
// drops the `request.destination` that would tell them apart, so this mark does.
//
// preview.ts imports this first: the API client keeps the fetch it finds when it loads.
const STORY_HEADER = "x-galaxy-story";

const inFlight = new Set<Request | XMLHttpRequest>();
let currentStory = "";
let lastActivity = 0;

function requestStarted(request: Request | XMLHttpRequest) {
    inFlight.add(request);
    lastActivity = performance.now();
}

function requestFinished(request: Request | XMLHttpRequest) {
    inFlight.delete(request);
    lastActivity = performance.now();
}

const originalFetch = window.fetch;
window.fetch = async (input, init) => {
    const request = new Request(input, init);
    request.headers.set(STORY_HEADER, currentStory);
    requestStarted(request);
    try {
        return await originalFetch(request);
    } finally {
        requestFinished(request);
    }
};

const originalSend = XMLHttpRequest.prototype.send;
XMLHttpRequest.prototype.send = function (body) {
    this.setRequestHeader(STORY_HEADER, currentStory);
    requestStarted(this);
    this.addEventListener("loadend", () => requestFinished(this), { once: true });
    originalSend.call(this, body);
};

/** Marks requests from here on as this story's, and stops waiting for an earlier story's. */
export function startStoryRequests(storyId: string) {
    currentStory = storyId;
    inFlight.clear();
}

/** The id of the story that sent the request, or null when the page is loading a file of its own. */
export function sendingStory(request: Request) {
    return request.headers.get(STORY_HEADER);
}

/**
 * Waits until no request is in flight and none has started or finished for `quietMs`, or
 * until `timeoutMs` has passed, so requests a story sends while rendering are answered
 * before it is checked.
 */
export async function requestsSettled(quietMs = 50, timeoutMs = 2000) {
    lastActivity = performance.now();
    const deadline = lastActivity + timeoutMs;
    do {
        await new Promise((resolve) => setTimeout(resolve, 10));
    } while ((inFlight.size > 0 || performance.now() - lastActivity < quietMs) && performance.now() < deadline);
}
