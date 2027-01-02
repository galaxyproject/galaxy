export interface DebounceLatestOptions<Result> {
    delay: number;
    /** `signal` is aborted as soon as this run's answer can no longer be used. */
    run: (signal: AbortSignal) => Promise<Result>;
    /** Called only for a run that is still the latest when it settles. */
    onResult: (result: Result) => void;
    onError?: (error: unknown) => void;
}

export interface DebouncedLatest {
    trigger(): void;
    cancel(): void;
}

export function debounceLatest<Result>(options: DebounceLatestOptions<Result>): DebouncedLatest {
    let timer: ReturnType<typeof setTimeout> | undefined;
    let inFlight: AbortController | undefined;

    async function start() {
        timer = undefined;
        const controller = new AbortController();
        inFlight = controller;
        let result: Result;
        try {
            result = await options.run(controller.signal);
        } catch (error) {
            // A dropped run usually fails because its request was aborted, which is not worth reporting.
            if (!controller.signal.aborted) {
                options.onError?.(error);
            }
            return;
        }
        if (!controller.signal.aborted) {
            options.onResult(result);
        }
    }

    function cancel() {
        clearTimeout(timer);
        timer = undefined;
        inFlight?.abort();
        inFlight = undefined;
    }

    function trigger() {
        cancel();
        timer = setTimeout(start, options.delay);
    }

    return { trigger, cancel };
}
