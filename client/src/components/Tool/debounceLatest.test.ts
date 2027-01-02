import { deferred } from "@tests/vitest/deferred";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { type DebouncedLatest, debounceLatest } from "./debounceLatest";

const DELAY = 500;

describe("debounceLatest", () => {
    let runs: ReturnType<typeof deferred<string>>[];
    let signals: AbortSignal[];
    let run: ReturnType<typeof vi.fn<(signal: AbortSignal) => Promise<string>>>;
    let onResult: ReturnType<typeof vi.fn<(result: string) => void>>;
    let onError: ReturnType<typeof vi.fn<(error: unknown) => void>>;
    let debounced: DebouncedLatest;

    beforeEach(() => {
        vi.useFakeTimers();
        runs = [];
        signals = [];
        run = vi.fn((signal: AbortSignal) => {
            signals.push(signal);
            const next = deferred<string>();
            runs.push(next);
            return next.promise;
        });
        onResult = vi.fn();
        onError = vi.fn();
        debounced = debounceLatest({ delay: DELAY, run, onResult, onError });
    });

    afterEach(() => {
        vi.useRealTimers();
    });

    it("runs once, after the delay, however often it is triggered", async () => {
        debounced.trigger();
        debounced.trigger();
        debounced.trigger();
        await vi.advanceTimersByTimeAsync(DELAY - 1);
        expect(run).not.toHaveBeenCalled();
        await vi.advanceTimersByTimeAsync(1);
        expect(run).toHaveBeenCalledTimes(1);
    });

    it("waits for a pause: a trigger during the wait starts the delay again", async () => {
        debounced.trigger();
        await vi.advanceTimersByTimeAsync(DELAY - 1);
        debounced.trigger();
        await vi.advanceTimersByTimeAsync(1);
        expect(run).not.toHaveBeenCalled();
        await vi.advanceTimersByTimeAsync(DELAY - 2);
        expect(run).not.toHaveBeenCalled();
        await vi.advanceTimersByTimeAsync(1);
        expect(run).toHaveBeenCalledTimes(1);
    });

    it("hands the answer of the latest run to onResult", async () => {
        debounced.trigger();
        await vi.advanceTimersByTimeAsync(DELAY);
        runs[0]!.resolve("first");
        await vi.advanceTimersByTimeAsync(0);
        expect(onResult).toHaveBeenCalledExactlyOnceWith("first");
    });

    it("drops an answer that arrives after a newer one", async () => {
        debounced.trigger();
        await vi.advanceTimersByTimeAsync(DELAY);
        debounced.trigger();
        await vi.advanceTimersByTimeAsync(DELAY);
        runs[1]!.resolve("second");
        runs[0]!.resolve("first");
        await vi.advanceTimersByTimeAsync(0);
        expect(onResult).toHaveBeenCalledExactlyOnceWith("second");
    });

    it("drops an answer for text that changed while it was in flight", async () => {
        debounced.trigger();
        await vi.advanceTimersByTimeAsync(DELAY);
        debounced.trigger();
        expect(signals[0]!.aborted).toBe(true);
        runs[0]!.resolve("first");
        await vi.advanceTimersByTimeAsync(0);
        expect(onResult).not.toHaveBeenCalled();
    });

    it("cancel drops the answer in flight and stops a pending timer", async () => {
        debounced.trigger();
        await vi.advanceTimersByTimeAsync(DELAY);
        // Nothing was triggered since the run started, so only cancel can have aborted it.
        debounced.cancel();
        expect(signals[0]!.aborted).toBe(true);
        runs[0]!.resolve("first");
        debounced.trigger();
        debounced.cancel();
        await vi.advanceTimersByTimeAsync(DELAY);
        expect(run).toHaveBeenCalledTimes(1);
        expect(onResult).not.toHaveBeenCalled();
    });

    it("reports a failure of the latest run, ignores one from a dropped run, and keeps going", async () => {
        debounced.trigger();
        await vi.advanceTimersByTimeAsync(DELAY);
        debounced.trigger();
        await vi.advanceTimersByTimeAsync(DELAY);
        runs[0]!.reject(new Error("aborted"));
        runs[1]!.reject(new Error("offline"));
        await vi.advanceTimersByTimeAsync(0);
        expect(onError).toHaveBeenCalledExactlyOnceWith(new Error("offline"));
        debounced.trigger();
        await vi.advanceTimersByTimeAsync(DELAY);
        runs[2]!.resolve("third");
        await vi.advanceTimersByTimeAsync(0);
        expect(onResult).toHaveBeenCalledExactlyOnceWith("third");
    });
});
