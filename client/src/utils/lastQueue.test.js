import { LastQueue } from "./lastQueue";

const x = 10;
const lastQueue = new LastQueue(x);

async function testPromise(args) {
    return new Promise((resolve) => resolve(args));
}

describe("test last-queue", () => {
    it("should only resolve the first and last promise", async () => {
        const results = [];
        for (let i = 0; i < x; i++) {
            lastQueue.enqueue(testPromise, i).then((response) => {
                results.push(response);
            });
        }
        await lastQueue.enqueue(testPromise, x).then((response) => {
            results.push(response);
        });
        expect(results).toEqual([0, x]);
    });

    it("should only resolve the last promise for each key", async () => {
        const results = [];
        for (let i = 0; i < x; i++) {
            for (let j = 0; j < x; j++) {
                lastQueue.enqueue(testPromise, i, i).then((response) => {
                    results.push(response);
                });
            }
        }
        await lastQueue.enqueue(testPromise, x, x).then((response) => {
            results.push(response);
        });
        expect(results).toEqual([...Array(x + 1).keys()]);
    });
});

describe("flush", () => {
    // no time passes in these tests, so an action that waits for the throttle period never runs
    beforeEach(() => {
        jest.useFakeTimers();
    });

    afterEach(() => {
        jest.useRealTimers();
    });

    function deferred() {
        let resolve;
        const promise = new Promise((r) => {
            resolve = r;
        });
        return { promise, resolve };
    }

    it("resolves at once if nothing is running or queued", async () => {
        const queue = new LastQueue(1000);
        await queue.flush();
    });

    it("waits for the running action and runs the queued one without the throttle period", async () => {
        const queue = new LastQueue(1000);
        const first = deferred();
        const done = [];
        const action = async (arg) => {
            if (arg === "first") {
                await first.promise;
            }
            done.push(arg);
        };

        queue.enqueue(action, "first");
        queue.enqueue(action, "skipped");
        queue.enqueue(action, "last");

        let flushed = false;
        const flush = queue.flush().then(() => {
            flushed = true;
        });
        await Promise.resolve();
        expect(done).toEqual([]);
        expect(flushed).toBe(false);

        first.resolve();
        await flush;
        expect(done).toEqual(["first", "last"]);
    });

    it("runs an action that was queued during the throttle period", async () => {
        const queue = new LastQueue(1000);
        const done = [];
        const action = async (arg) => done.push(arg);

        await queue.enqueue(action, "first");
        queue.enqueue(action, "last");
        expect(done).toEqual(["first"]);

        await queue.flush();
        expect(done).toEqual(["first", "last"]);
    });

    it("resolves if an action fails", async () => {
        const queue = new LastQueue(1000);
        const failed = queue.enqueue(async () => {
            throw new Error("failed");
        });
        const last = queue.enqueue(async () => "last");

        await queue.flush();
        await expect(failed).rejects.toThrow("failed");
        await expect(last).resolves.toBe("last");
    });

    it("keeps the throttle period for actions that are enqueued after it", async () => {
        const queue = new LastQueue(1000);
        const done = [];
        const action = async (arg) => done.push(arg);

        queue.enqueue(action, "first");
        await queue.flush();
        queue.enqueue(action, "throttled");
        await jest.advanceTimersByTimeAsync(999);
        expect(done).toEqual(["first"]);

        await jest.advanceTimersByTimeAsync(1);
        expect(done).toEqual(["first", "throttled"]);
    });
});
