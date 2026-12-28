<script setup lang="ts">
import { faArrowRight, faInfoCircle, faRedo } from "@fortawesome/free-solid-svg-icons";
import { BSkeleton } from "bootstrap-vue";
import { computed, ref, toRef, watch } from "vue";
import { useRoute } from "vue-router";

import { fetchInvocationForJob } from "@/api/invocations";
import type { CardAction } from "@/components/Common/GCard.types";
import { useJobConsoleOutput, useJobDetails } from "@/composables/jobDetails";
import { useRerunnableTool } from "@/composables/rerunnableTool";
import { errorMessageAsString } from "@/utils/simple-error";
import { stateIsTerminal } from "@/utils/utils";

import type { JobMessage } from "../../api/jobs";

import CodeRow from "./CodeRow.vue";
import JobIdChip from "./JobIdChip.vue";
import GAlert from "@/components/BaseComponents/GAlert.vue";
import DetailBlock from "@/components/Common/DetailBlock.vue";
import GCard from "@/components/Common/GCard.vue";
import CopyToClipboard from "@/components/CopyToClipboard.vue";
import HelpText from "@/components/Help/HelpText.vue";
import UtcDate from "@/components/UtcDate.vue";

const props = withDefaults(
    defineProps<{
        jobId: string;
        /** If `true`, the job's update and create times, as well as time to finish are shown. */
        includeTimes?: boolean;
        /** If `true`, the rerun indicator is shown. */
        includeRerunIndicator?: boolean;
        /** If `true`, we render a "View full details" button */
        includeViewFullDetailsButton?: boolean;
        /** If provided, this component will skip fetching the invocation ID for the job. */
        invocationId?: string;
        /** If `true`, the section is collapsible */
        collapsible?: boolean;
        /** Controls collapse state externally (e.g. a parent that also needs to persist or force
         * it open). Omit to toggle it locally, uncontrolled and unpersisted. */
        collapsed?: boolean;
    }>(),
    // `collapsed` must default to `undefined` (not Vue's implicit `false` for booleans), otherwise
    // the component always considers itself controlled and can't toggle on its own.
    { invocationId: undefined, collapsed: undefined },
);

const emit = defineEmits<{
    (e: "update:collapsed", value: boolean): void;
}>();

const route = useRoute();

/** Whether the collapsible job information card is collapsed. */
const internalCollapsed = ref(false);
const collapsed = computed({
    get: () => (props.collapsed !== undefined ? props.collapsed : internalCollapsed.value),
    set: (value) => {
        if (props.collapsed !== undefined) {
            emit("update:collapsed", value);
        } else {
            internalCollapsed.value = value;
        }
    },
});

/** Invocation ID for the run that the job might have come from. It is `null` if the job has no associated invocation,
 * or `undefined` if it has not been fetched yet.
 */
const fetchedInvocationId = ref<string | null | undefined>(props.invocationId);
const invocationLookupError = ref<string | null>(null);

const { job, error } = useJobDetails(toRef(props, "jobId"));

// Only resolve the tool (possibly fetching it) when the rerun indicator is actually requested
const { canRerun } = useRerunnableTool(computed(() => (props.includeRerunIndicator ? job.value?.tool_id : undefined)));

const jobIsRunning = computed(() => job.value?.state === "running");

// Console output is only polled while the job is actively running
const consoleOutputJobId = computed(() => (jobIsRunning.value ? props.jobId : undefined));
const { stdout: polledStdout, stderr: polledStderr } = useJobConsoleOutput(consoleOutputJobId);

const stdout_text = computed(() =>
    job.value && stateIsTerminal({ state: job.value.state }) ? (job.value.tool_stdout ?? "") : polledStdout.value,
);
const stderr_text = computed(() =>
    job.value && stateIsTerminal({ state: job.value.state }) ? (job.value.tool_stderr ?? "") : polledStderr.value,
);

const routeToInvocation = computed(() => `/workflows/invocations/${fetchedInvocationId.value}`);

// Curious as to why we're trying to access tool_version and traceback like this, when they don't exist on
// `ShowFullJobResponse`? Possibly historical reasons or maybe the `JobProvider` can return different types (doesn't seem like it)?
const toolVersion = computed(() =>
    job.value && "tool_version" in job.value ? (job.value?.tool_version as string) : null,
);
const traceback = computed(() => (job.value && "traceback" in job.value ? (job.value?.traceback as string) : null));

const primaryActions = computed<CardAction[]>(() => {
    const actions: CardAction[] = [];
    if (props.includeViewFullDetailsButton && route.path !== `/jobs/${props.jobId}/view`) {
        actions.push({
            id: "go-to-job-details",
            class: "text-decoration-none",
            label: "View full details",
            icon: faArrowRight,
            title: "View full job details",
            to: `/jobs/${props.jobId}/view`,
            size: "md",
            variant: "link",
        });
    }
    if (props.includeRerunIndicator && job.value && canRerun.value) {
        actions.push({
            id: "job-info-card-rerun",
            class: "text-decoration-none",
            label: "Rerun",
            icon: faRedo,
            title: "Rerun this job",
            to: `/?job_id=${props.jobId}`,
            size: "md",
            variant: "link",
        });
    }
    return actions;
});

const metadataDetail = ref<Record<string, string>>({
    exit_code: `Tools may use exit codes to indicate specific execution errors. Many programs use 0 to indicate success and non-zero exit codes to indicate errors. Galaxy allows each tool to specify exit codes that indicate errors. https://docs.galaxyproject.org/en/master/dev/schema.html#tool-stdio-exit-code`,
    error_level: `NO_ERROR = 0<br>LOG = 1<br>QC = 1.1<br>WARNING = 2<br>FATAL = 3<br>FATAL_OOM = 4<br>MAX = 4`,
});

function filterMetadata(jobMessages: JobMessage[]): Partial<JobMessage>[] {
    return jobMessages.map((item) => {
        return Object.entries(item).reduce((acc: Record<string, unknown>, [key, value]) => {
            if (value) {
                acc[key] = value;
            }
            return acc;
        }, {});
    });
}

// Reset the fetched invocation ID as soon as the job ID changes and no invocation ID is provided
watch(
    () => props.jobId,
    (newId, oldId) => {
        if (!props.invocationId && newId !== oldId) {
            fetchedInvocationId.value = undefined;
            invocationLookupError.value = null;
        }
    },
);

// Fetches the invocation for the given job id to get the associated invocation id. Watches whether
// the job has loaded rather than the job object itself, which changes on every poll.
watch(
    [() => props.jobId, () => !!job.value],
    async ([jobId, jobLoaded], _old, onCleanup) => {
        // A lookup still in flight when the job changes belongs to the old job. Comparing ids isn't
        // enough: switching away and back to the same job would accept the original lookup.
        let cancelled = false;
        onCleanup(() => (cancelled = true));
        if (!jobLoaded || !jobId || fetchedInvocationId.value !== undefined) {
            return;
        }
        let invocation;
        try {
            invocation = await fetchInvocationForJob(jobId);
            if (cancelled) {
                return;
            }
            invocationLookupError.value = null;
            if (invocation) {
                fetchedInvocationId.value = invocation.id;
            } else {
                // The job does not have an associated invocation
                fetchedInvocationId.value = null;
            }
        } catch (e) {
            if (cancelled) {
                return;
            }
            invocationLookupError.value = errorMessageAsString(e);
            fetchedInvocationId.value = null;
        }
    },
    { immediate: true },
);

// Animate the skeleton -> real content swap by expanding to the content's natural height
// (rather than popping in at full height instantly)
function onJobInfoEnter(el: Element, done: () => void) {
    const target = el as HTMLElement;
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
        done();
        return;
    }
    target.style.overflow = "hidden";
    target.style.height = "0px";
    target.style.opacity = "0";
    requestAnimationFrame(() => {
        target.style.transition = "height 0.3s ease, opacity 0.3s ease";
        target.style.height = `${target.scrollHeight}px`;
        target.style.opacity = "1";
    });
    setTimeout(done, 300);
}

function onJobInfoAfterEnter(el: Element) {
    const target = el as HTMLElement;
    target.style.height = "";
    target.style.overflow = "";
    target.style.transition = "";
}

// The skeleton itself never needs an animated exit as it's replaced instantly so the
// entering content's height animation is the only motion the user sees.
function onJobInfoLeave(el: Element, done: () => void) {
    done();
}
</script>

<template>
    <DetailBlock
        v-model:collapsed="collapsed"
        :header-icon="faInfoCircle"
        title="Job Execution Details"
        :collapsible="props.collapsible">
        <template v-slot:custom-content>
            <GCard :primary-actions="primaryActions">
                <template v-slot:description>
                    <transition
                        name="job-info-reveal"
                        @enter="onJobInfoEnter"
                        @after-enter="onJobInfoAfterEnter"
                        @leave="onJobInfoLeave">
                        <GAlert v-if="error && !job" variant="danger">{{ errorMessageAsString(error) }}</GAlert>
                        <div
                            v-else-if="!job"
                            key="skeleton"
                            class="job-info-skeleton px-2 py-2"
                            data-description="job information loading">
                            <BSkeleton animation="wave" width="40%" />
                            <BSkeleton animation="wave" width="25%" />
                            <BSkeleton animation="wave" width="60%" />
                            <BSkeleton animation="wave" width="90%" />
                            <BSkeleton animation="wave" width="75%" />
                        </div>
                        <div v-else key="content">
                            <table id="job-information" class="tabletip info_data_table job-info-table">
                                <tbody>
                                    <tr v-if="job.tool_id">
                                        <td>Galaxy Tool ID</td>
                                        <td id="galaxy-tool-id">
                                            {{ job.tool_id }}
                                            <CopyToClipboard
                                                message="Tool ID was copied to your clipboard"
                                                :text="job.tool_id"
                                                title="Copy Tool ID" />
                                        </td>
                                    </tr>
                                    <tr v-if="job.state">
                                        <td>Job State</td>
                                        <td data-description="galaxy-job-state">
                                            <HelpText :uri="`galaxy.jobs.states.${job.state}`" :text="job.state" />
                                        </td>
                                    </tr>
                                    <tr v-if="job.exit_code !== null && job.exit_code !== undefined">
                                        <td>Tool <HelpText uri="unix.exitCode" text="Exit Code" /></td>
                                        <td id="exit-code">{{ job.exit_code }}</td>
                                    </tr>
                                    <tr v-if="toolVersion">
                                        <td>Galaxy Tool Version</td>
                                        <td id="galaxy-tool-version">{{ toolVersion }}</td>
                                    </tr>
                                    <tr v-if="props.includeTimes">
                                        <td>Created</td>
                                        <td v-if="job.create_time" id="created">
                                            <UtcDate :date="job.create_time" mode="pretty" />
                                        </td>
                                    </tr>
                                    <tr v-if="props.includeTimes">
                                        <td>Updated</td>
                                        <td v-if="job.update_time" id="updated">
                                            <UtcDate :date="job.update_time" mode="pretty" />
                                        </td>
                                    </tr>
                                    <tr v-if="job.job_messages && job.job_messages.length > 0" id="job-messages">
                                        <td>Job Messages</td>
                                        <td>
                                            <div v-if="Array.isArray(job.job_messages)" class="pl-2">
                                                <div
                                                    v-for="(message, m) in filterMetadata(job.job_messages)"
                                                    :key="m"
                                                    class="job-message">
                                                    <div v-if="job.job_messages.length > 1">
                                                        <u>Job Message {{ m + 1 }}:</u>
                                                    </div>
                                                    <ul class="pl-0 mb-0">
                                                        <li v-for="(value, name, i) in message" :key="i">
                                                            <span
                                                                v-if="metadataDetail[name]"
                                                                v-g-tooltip.html
                                                                class="tooltipJobInfo"
                                                                :title="metadataDetail[name]">
                                                                <strong>{{ name }}:</strong>
                                                            </span>
                                                            <strong v-else>{{ name }}:</strong>
                                                            {{ value }}
                                                        </li>
                                                    </ul>
                                                    <hr v-if="m + 1 < job.job_messages.length" />
                                                </div>
                                            </div>
                                            <div v-else>
                                                {{ job.job_messages }}
                                            </div>
                                        </td>
                                    </tr>

                                    <slot name="extra-table-rows" />

                                    <tr v-if="job && job.id">
                                        <td>Job API ID</td>
                                        <td id="encoded-job-id">
                                            <JobIdChip :id="job.id" />
                                        </td>
                                    </tr>
                                    <tr v-if="job.copied_from_job_id">
                                        <td>Copied from Job API ID</td>
                                        <td id="encoded-copied-from-job-id">
                                            <JobIdChip :id="job.copied_from_job_id" label="Source Job API ID" />
                                        </td>
                                    </tr>
                                    <tr v-if="fetchedInvocationId">
                                        <td>Workflow Invocation</td>
                                        <td>
                                            <router-link :to="routeToInvocation">{{ fetchedInvocationId }}</router-link>
                                        </td>
                                    </tr>
                                    <tr v-else-if="invocationLookupError">
                                        <td>Workflow Invocation</td>
                                        <td id="invocation-lookup-error" class="text-danger">
                                            Could not determine the workflow invocation: {{ invocationLookupError }}
                                        </td>
                                    </tr>
                                </tbody>
                            </table>

                            <div class="px-2 py-2">
                                <CodeRow
                                    v-if="job.command_line"
                                    id="command-line"
                                    help-uri="unix.commandLine"
                                    :code-label="'Command Line'"
                                    :code-item="job.command_line" />
                                <CodeRow
                                    id="stdout"
                                    help-uri="unix.stdout"
                                    :code-label="'Tool Standard Output'"
                                    :code-item="stdout_text" />
                                <CodeRow
                                    id="stderr"
                                    help-uri="unix.stderr"
                                    :code-label="'Tool Standard Error'"
                                    :code-item="stderr_text" />
                                <CodeRow
                                    v-if="traceback"
                                    id="traceback"
                                    help-uri="unix.traceback"
                                    :code-label="'Unexpected Job Errors'"
                                    :code-item="traceback" />
                                <slot name="extra-code-rows" />
                            </div>
                        </div>
                    </transition>
                </template>

                <template v-slot:update-time>
                    <i v-if="props.includeViewFullDetailsButton" class="mb-0">
                        View more information on the details page.
                    </i>
                </template>
            </GCard>
        </template>
    </DetailBlock>
</template>
<style scoped lang="scss">
.tooltipJobInfo {
    text-decoration-line: underline;
    text-decoration-style: dashed;
}

.job-info-skeleton {
    display: flex;
    flex-direction: column;
    gap: 0.6rem;
}

.job-info-table {
    :deep(tr) {
        td {
            padding: 0.25rem 0.5rem;
            vertical-align: baseline;
            border-bottom: none;
        }

        &:hover td {
            background-color: var(--color-blue-100);
        }

        td:first-child {
            font-size: 0.78rem;
            font-weight: 700;
            color: var(--color-grey-600);
        }

        td:last-child {
            color: var(--color-blue-700);
        }
    }
}
</style>
