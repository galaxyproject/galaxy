<script setup>
import { faCheck, faTimes } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { BCard, BLink } from "bootstrap-vue";
import { storeToRefs } from "pinia";
import { computed, onMounted, onUnmounted, ref } from "vue";

import { useResourceWatcher } from "@/composables/resourceWatcher";
import { useToolStore } from "@/stores/toolStore";
import { errorMessageAsString } from "@/utils/simple-error";

import { Services } from "../services";

import InstallationActions from "./InstallationActions.vue";
import InstallationSettings from "./InstallationSettings.vue";
import RepositoryTools from "./RepositoryTools.vue";
import GAlert from "@/components/BaseComponents/GAlert.vue";
import GTable from "@/components/Common/GTable.vue";
import LoadingSpan from "@/components/LoadingSpan.vue";

const props = defineProps({
    repo: {
        type: Object,
        required: true,
    },
    toolshedUrl: {
        type: String,
        required: true,
    },
});

const services = new Services();

const toolStore = useToolStore();
const { fetchToolSections, invalidate: invalidateTools } = toolStore;
// A ref, so the install dialog follows the sections invalidate() replaces.
const { toolSections } = storeToRefs(toolStore);

const repositoryWatcher = useResourceWatcher(() => loadInstalledRepositories(), {
    shortPollingInterval: 2000,
    enableBackgroundPolling: false,
});

const repoFields = [
    { key: "numeric_revision", label: "Revision" },
    { key: "tools", label: "Tools and Versions" },
    { key: "profile", label: "Requires" },
    { key: "missing_test_components", label: "Tests" },
    { key: "status" },
    { key: "actions", label: "", class: "toolshed-repo-actions" },
];

const statusError = "Error";
const statusInstalled = "Installed";
const statusUninstalled = "Uninstalled";

const revisionStateMap = new Map();
const revisionWaitStateMap = new Map();
let isMounted = true;

const selectedChangeset = ref();
const selectedRequiresPanel = ref(false);
const repoTable = ref([]);
const showSettings = ref(false);
const error = ref();
const loading = ref(true);

const isActionBusy = computed(() => (item) => {
    return revisionWaitStateMap.has(item.changeset_revision);
});

onMounted(() => {
    load();
    fetchToolSections("default");
    startWatchingRepository();
});

onUnmounted(() => {
    stopWatchingRepository();
});

async function load() {
    try {
        const response = await services.getRepository(props.toolshedUrl, props.repo.id);
        repoTable.value = response ?? [];
        loadInstalledRepositories();
    } catch (e) {
        error.value = errorMessageAsString(e);
        loading.value = false;
    }
}

/** @param toolsAreCurrent Whether the tools were refreshed just before, so no status found here is news to them. */
async function loadInstalledRepositories(toolsAreCurrent = false) {
    try {
        const revisions = await services.getInstalledRepositoriesByName(props.repo.name, props.repo.owner);

        refreshRepositoryStatus(revisions, toolsAreCurrent);
    } catch (e) {
        error.value = errorMessageAsString(e);
    } finally {
        loading.value = false;
    }
}

function refreshRepositoryStatus(updatedRevisions, toolsAreCurrent) {
    let toolboxChanged = false;
    repoTable.value.forEach((x) => {
        const repoRevision = updatedRevisions[x.changeset_revision];
        if (!repoRevision) {
            return;
        }
        revisionStateMap.set(x.changeset_revision, repoRevision);
        if (repoRevision.status !== x.status) {
            toolboxChanged = toolboxChanged || changesToolbox(x, repoRevision.status);
            x.status = repoRevision.status;
            x.installed = repoRevision.installed;
        }

        if (hasReachedExpectedState(x.changeset_revision) || !isFinalState(repoRevision.status)) {
            // We don't need to particularly watch this revision anymore
            removeRevisionFromWatchList(x.changeset_revision);
        }
    });

    if (toolboxChanged && !toolsAreCurrent) {
        refreshTools();
    }

    repoTable.value = [...repoTable.value];
}

function refreshTools() {
    invalidateTools();
    if (isMounted) {
        // the install dialog lists the panel sections
        fetchToolSections("default");
    }
}

/**
 * Sends a request that installs or uninstalls a revision, and refreshes the tools when it
 * succeeds. Galaxy answers once the work is done, also for dependency repositories and after
 * these details were closed. If the request fails, the status is what is left to go by.
 */
async function requestToolboxChange(expected, request) {
    waitForRevisionStatus(expected);
    try {
        await request();
        refreshTools();
        if (isMounted) {
            // Read the status the work ended in now, or the next poll would take it for
            // another change and refresh the tools a second time.
            await loadInstalledRepositories(true);
        }
    } catch (e) {
        error.value = errorMessageAsString(e);
    }
}

/** Whether a revision's tools joined or left the toolbox, going by the new status reported for it. */
function changesToolbox(revision, newStatus) {
    // The first status seen for a revision is how it already was, unless a change was asked for here.
    const changed = revision.status !== undefined || revisionWaitStateMap.has(revision.changeset_revision);
    return changed && [statusInstalled, statusUninstalled].includes(newStatus);
}

function isFinalState(status) {
    return [statusError, statusInstalled, statusUninstalled].includes(status);
}

function removeRevisionFromWatchList(changesetRevision) {
    if (revisionWaitStateMap.has(changesetRevision)) {
        revisionWaitStateMap.delete(changesetRevision);
    }
}

function hasReachedExpectedState(changesetRevision) {
    const revisionState = revisionStateMap.get(changesetRevision);
    if (!revisionState) {
        return false;
    }
    const revisionWaitState = revisionWaitStateMap.get(changesetRevision);
    if (!revisionWaitState) {
        // No expected state set, consider it done
        return true;
    }
    const hasReachedExpectedState = revisionWaitState.waitForStates.includes(revisionState.status);
    return hasReachedExpectedState;
}

function onHide() {
    showSettings.value = false;
}

function setupRepository(details) {
    selectedChangeset.value = details.changeset_revision;
    selectedRequiresPanel.value =
        details.includes_tools_for_display_in_tool_panel || details.repository.type === "repository_suite_definition";
    showSettings.value = true;
}

function onInstallRepository(details) {
    const expected = { changesetRevision: details.changeset_revision, waitForStates: [statusInstalled, statusError] };
    return requestToolboxChange(expected, async () => {
        await services.installRepository(details);
        showSettings.value = false;
    });
}

function uninstallRepository(details, waitForStates = [statusUninstalled, statusError]) {
    const expected = { changesetRevision: details.changeset_revision, waitForStates };
    return requestToolboxChange(expected, () =>
        services.uninstallRepository({
            tool_shed_url: props.toolshedUrl,
            name: props.repo.name,
            owner: props.repo.owner,
            changeset_revision: details.changeset_revision,
        }),
    );
}

function resetRepository(details) {
    return uninstallRepository(details, [statusUninstalled]);
}

function waitForRevisionStatus({ changesetRevision, waitForStates }) {
    revisionWaitStateMap.set(changesetRevision, { waitForStates });
    repoTable.value = [...repoTable.value];
}

function startWatchingRepository() {
    repositoryWatcher.startWatchingResource();
}

function stopWatchingRepository() {
    // Not stopWatchingResource(): a stopped watcher starts polling again when the tab is next shown.
    repositoryWatcher.dispose();
    isMounted = false;
    revisionStateMap.clear();
    revisionWaitStateMap.clear();
}
</script>

<template>
    <BCard>
        <div class="mb-1">{{ repo.long_description }}</div>
        <div class="mb-3">
            <BLink :href="repo.repository_url" target="_blank">Show additional details and dependencies.</BLink>
        </div>
        <div>
            <LoadingSpan v-if="loading" message="Loading repository details" />
            <div v-else>
                <GAlert v-if="error" variant="danger" show>
                    {{ error }}
                </GAlert>
                <div v-else class="border rounded">
                    <GTable borderless :items="repoTable" :fields="repoFields" class="text-center m-0">
                        <template v-slot:cell(numeric_revision)="row">
                            <span class="font-weight-bold">{{ row.value }}</span>
                        </template>
                        <template v-slot:cell(tools)="row">
                            <RepositoryTools :tools="row.value" />
                        </template>
                        <template v-slot:cell(profile)="row">
                            {{ row.value ? `+${row.value}` : "-" }}
                        </template>
                        <template v-slot:cell(missing_test_components)="row">
                            <FontAwesomeIcon v-if="!row.value" :icon="faCheck" class="text-success" />
                            <FontAwesomeIcon v-else :icon="faTimes" class="text-danger" />
                        </template>
                        <template v-slot:cell(status)="row">
                            <template v-if="row.item.status">
                                <LoadingSpan v-if="!isFinalState(row.item.status)" :message="row.item.status" />
                            </template>
                            <template v-else> - </template>
                        </template>
                        <template v-slot:cell(actions)="row">
                            <InstallationActions
                                :status="row.item.status"
                                :is-busy="isActionBusy(row.item)"
                                @onInstall="setupRepository(row.item)"
                                @onUninstall="uninstallRepository(row.item)"
                                @onReset="resetRepository(row.item)" />
                        </template>
                    </GTable>

                    <InstallationSettings
                        v-if="showSettings && selectedChangeset"
                        :repo="repo"
                        :toolshed-url="toolshedUrl"
                        :changeset-revision="selectedChangeset"
                        :requires-panel="selectedRequiresPanel"
                        :current-panel="toolSections['default']"
                        @hide="onHide"
                        @ok="onInstallRepository" />
                </div>
            </div>
        </div>
    </BCard>
</template>

<style lang="scss">
// make actions take up less space
.toolshed-repo-actions {
    width: 10%;
    min-width: 120px;
}
</style>
