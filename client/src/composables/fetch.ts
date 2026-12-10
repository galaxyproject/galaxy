import { computed, type Ref, ref, watch } from "vue";

import { ERROR_STATES, TERMINAL_STATES } from "@/api/jobs";
import {
    type FetchDataPayload,
    type FetchDataResponse,
    fetchDatasetsToResponse,
    fetchJobErrorMessage,
    fetchResponseToJobId,
} from "@/api/tools";
import { useJobDetails } from "@/composables/jobDetails";
import { useResourceWatcher } from "@/composables/resourceWatcher";
import { useJobStore } from "@/stores/jobStore";
import { errorMessageAsString } from "@/utils/simple-error";

export function useJobWatcher(jobId: Ref<string | undefined>) {
    const { fetchJob } = useJobStore();
    const { job } = useJobDetails(jobId, { poll: false });
    const jobRequestError = ref<string | undefined>(undefined);

    async function jobResourceHandler() {
        if (!jobId.value) {
            return;
        }
        jobRequestError.value = undefined;
        try {
            await fetchJob({ id: jobId.value! });
        } catch (error) {
            jobRequestError.value = `Error requesting job: ${errorMessageAsString(error)}`;
        }
    }

    const { startWatchingResourceIfNeeded, stopWatchingResourceIfNeeded } = useResourceWatcher(jobResourceHandler);

    watch(
        job,
        (job) => {
            if (job) {
                const newJobState = job.state;
                const isTerminal = TERMINAL_STATES.indexOf(newJobState) !== -1;
                if (isTerminal) {
                    stopWatchingResourceIfNeeded();
                }
            } else {
                startWatchingResourceIfNeeded();
            }
        },
        {
            immediate: true,
        },
    );

    return {
        job,
        jobRequestError,
    };
}

export function useFetchJobMonitor() {
    const fetchJobId = ref<string | undefined>(undefined);

    const { job, jobRequestError } = useJobWatcher(fetchJobId);

    const fetchResponse = ref<FetchDataResponse | undefined>(undefined);
    const fetchComplete = ref(false);
    const fetchRequestError = ref<string | undefined>(undefined);
    const jobFailedError = ref<string | undefined>(undefined);
    const waitingOnFetch = ref(false);

    async function fetchAndWatch(payload: FetchDataPayload) {
        waitingOnFetch.value = true;
        fetchComplete.value = false;
        fetchRequestError.value = undefined;
        jobFailedError.value = undefined;
        try {
            const response = await fetchDatasetsToResponse(payload);
            fetchJobId.value = fetchResponseToJobId(response);
            fetchResponse.value = response;
        } catch (e) {
            fetchRequestError.value = `Error importing data: ${errorMessageAsString(e)}`;
            waitingOnFetch.value = false;
        }
    }

    watch(job, (newValue) => {
        const state = newValue?.state ?? "new";
        if (TERMINAL_STATES.indexOf(state) !== -1) {
            if (ERROR_STATES.indexOf(state) !== -1) {
                jobFailedError.value = fetchJobErrorMessage(newValue!);
            } else {
                fetchComplete.value = true;
            }
            waitingOnFetch.value = false;
        }
    });

    const fetchError = computed(() => {
        return fetchRequestError.value || jobRequestError.value || jobFailedError.value;
    });

    // The import has failed for good: the request itself or the job. A failed status poll
    // (`jobRequestError`) is left out, since the watcher keeps polling and the job may still finish.
    const fetchFailed = computed(() => {
        return fetchRequestError.value || jobFailedError.value;
    });

    return {
        fetchJobId,
        fetchAndWatch,
        fetchComplete,
        fetchError,
        fetchFailed,
        fetchResponse,
        job,
        waitingOnFetch,
    };
}
