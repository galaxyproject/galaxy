import { computed, getCurrentScope, onScopeDispose, readonly, type Ref, ref } from "vue";

import { errorMessageAsString } from "@/utils/simple-error";

const DEFAULT_POLL_DELAY = 10000;

/**
 * Represents the data that can be stored and restored to monitor the status of a task.
 */
export interface StoredTaskStatus {
    /**
     * The status of the task when it was last checked.
     * The meaning of the status string is up to the monitor implementation.
     */
    taskStatus?: string;

    /**
     * The reason why the task has failed in case of an error.
     */
    failureReason?: string;
}

interface FetchStatusOptions {
    /** Whether to keep polling for updates after the initial fetch. */
    keepPolling?: boolean;
}

/**
 * Represents a task monitor that can be used to wait for a background task to complete or
 * check its status.
 */
export interface TaskMonitor {
    /**
     * Waits for a particular task ID to be completed.
     * While the task is pending, the state will be updated every `pollDelayInMs` by polling the server.
     * @param taskId The task ID
     * @param pollDelayInMs The time (milliseconds) between poll requests to update the task state.
     */
    waitForTask: (taskId: string, pollDelayInMs?: number) => Promise<void>;

    /**
     * Stops waiting for the task to complete.
     * This will stop polling requests, including any request already in flight.
     * Called automatically when the owning component or effect scope is disposed.
     */
    stopWaitingForTask: () => void;

    /**
     * Whether the task is currently running.
     */
    isRunning: Readonly<Ref<boolean>>;

    /**
     * Whether the task has been completed successfully.
     */
    isCompleted: Readonly<Ref<boolean>>;

    /**
     * Indicates the task has failed and will not yield results.
     */
    hasFailed: Readonly<Ref<boolean>>;

    /**
     * The reason why the task has failed.
     */
    failureReason: Readonly<Ref<string | undefined>>;

    /**
     * If true, the status of the task cannot be determined because of a request error.
     */
    requestHasFailed: Readonly<Ref<boolean>>;

    /**
     * The current status of the task.
     * The meaning of the status string is up to the monitor implementation.
     */
    taskStatus: Readonly<Ref<string | undefined>>;

    /**
     * Loads the status of the task from a stored value.
     * @param persistedTaskStatus The stored state of the task.
     */
    loadStatus: (persistedTaskStatus: StoredTaskStatus) => void;

    /**
     * Fetches the current status of the task from the server and updates the internal state.
     * @param taskId The task ID to fetch the status for.
     * @param options Options for fetching the status.
     */
    fetchTaskStatus: (taskId: string, options?: FetchStatusOptions) => Promise<void>;

    /**
     * Determines if the status represents a final state.
     * @param status The status string to check.
     * @returns True if the status is a final state and is not expected to change.
     */
    isFinalState: (status?: string) => boolean;

    /**
     * If defined, the time (in milliseconds) after which the task should be considered expired.
     * Requests to check the task status after this time should be avoided. As they are not guaranteed to return the correct status.
     */
    expirationTime?: number;
}

/**
 * Composable for waiting (polling) on generic background tasks or processes.
 */
export function useGenericMonitor(options: {
    /** Function to fetch the status of a task or process.
     * The function should return a string representing the current status of the task.
     * The meaning of the status string is determined by the `completedCondition` and `failedCondition` functions.
     */
    fetchStatus: (taskId: string) => Promise<string>;

    /** Function to determine if the task has finished. */
    completedCondition: (status?: string) => boolean;

    /** Function to determine if the task has failed. */
    failedCondition: (status?: string) => boolean;

    /** Function to retrieve the error message when the task has failed. */
    fetchFailureReason: (taskId: string) => Promise<string>;

    /** Default delay between polling requests in milliseconds.
     * By default, this is set to 10 seconds.
     * The delay can be overridden when calling `waitForTask`.
     */
    defaultPollDelay?: number;

    /** Double the polling delay after each check, up to this limit in milliseconds. */
    maxPollDelay?: number;

    /** Optional expiration time for the task in milliseconds.
     * After this time, the task should be considered expired.
     * Requests to check the task status after this time should be avoided.
     */
    expirationTime?: number;

    /** How many status requests in a row may fail before `requestHasFailed` is set and polling stops.
     * By default, the first failed request does.
     */
    maxRequestFailures?: number;
}): TaskMonitor {
    let timeout: NodeJS.Timeout | null = null;
    let pollGeneration = 0;
    let disposed = false;
    let pollDelay = options.defaultPollDelay ?? DEFAULT_POLL_DELAY;
    let nextPollDelay = pollDelay;
    let requestFailuresInARow = 0;

    const isRunning = ref(false);
    const taskStatus = ref<string>();
    const requestId = ref<string>();
    const requestHasFailed = ref(false);
    const failureReason = ref<string>();

    const isCompleted = computed(() => options.completedCondition(taskStatus.value));
    const hasFailed = computed(() => options.failedCondition(taskStatus.value));

    function isFinalState(status?: string) {
        return options.completedCondition(status) || options.failedCondition(status);
    }

    function loadStatus(persistedTaskStatus: StoredTaskStatus) {
        taskStatus.value = persistedTaskStatus.taskStatus;
        failureReason.value = persistedTaskStatus.failureReason;
    }

    async function waitForTask(taskId: string, pollDelayInMs?: number) {
        pollDelay = pollDelayInMs ?? pollDelay;
        nextPollDelay = pollDelay;
        resetState();
        requestId.value = taskId;
        return fetchTaskStatus(taskId);
    }

    async function fetchTaskStatus(taskId: string, fetchOptions: FetchStatusOptions = { keepPolling: true }) {
        if (disposed) {
            return;
        }
        const generation = pollGeneration;
        try {
            isRunning.value = true;
            const result = await options.fetchStatus(taskId);
            if (generation !== pollGeneration) {
                return;
            }
            requestFailuresInARow = 0;
            taskStatus.value = result;
            if (isCompleted.value || hasFailed.value) {
                isRunning.value = false;
                if (hasFailed.value) {
                    const errorMessage = await options.fetchFailureReason(taskId);
                    failureReason.value = errorMessage;
                }
            } else if (fetchOptions.keepPolling) {
                pollAfterDelay(taskId);
            }
        } catch (err) {
            if (generation !== pollGeneration) {
                return;
            }
            requestFailuresInARow++;
            if (fetchOptions.keepPolling && requestFailuresInARow < (options.maxRequestFailures ?? 1)) {
                pollAfterDelay(taskId);
            } else {
                handleError(errorMessageAsString(err));
            }
        }
    }

    function pollAfterDelay(id: string) {
        resetTimeout();
        timeout = setTimeout(() => {
            fetchTaskStatus(id);
        }, nextPollDelay);
        if (options.maxPollDelay !== undefined) {
            nextPollDelay = Math.min(nextPollDelay * 2, Math.max(pollDelay, options.maxPollDelay));
        }
    }

    function handleError(err: string) {
        taskStatus.value = err.toString();
        requestHasFailed.value = true;
        isRunning.value = false;
        resetTimeout();
    }

    function resetTimeout() {
        if (timeout) {
            clearTimeout(timeout);
            timeout = null;
        }
    }

    function stopWaitingForTask() {
        pollGeneration++;
        resetTimeout();
    }

    if (getCurrentScope()) {
        onScopeDispose(() => {
            disposed = true;
            stopWaitingForTask();
        });
    }

    function resetState() {
        resetTimeout();
        requestFailuresInARow = 0;
        taskStatus.value = undefined;
        requestHasFailed.value = false;
        isRunning.value = false;
    }

    return {
        waitForTask,
        stopWaitingForTask,
        isFinalState,
        loadStatus,
        fetchTaskStatus,
        isRunning: readonly(isRunning),
        isCompleted: readonly(isCompleted),
        hasFailed: readonly(hasFailed),
        failureReason: readonly(failureReason),
        requestHasFailed: readonly(requestHasFailed),
        taskStatus: readonly(taskStatus),
        expirationTime: options.expirationTime,
    };
}
