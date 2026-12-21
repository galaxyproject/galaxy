<script setup lang="ts">
import { faBuilding, faUser } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { computed } from "vue";
import { RouterLink } from "vue-router";

import type { StoredWorkflowDetailed } from "@/api/workflows";
import { getFullAppUrl } from "@/app/utils";
import { useUserStore } from "@/stores/userStore";

import Heading from "@/components/Common/Heading.vue";
import CopyToClipboard from "@/components/CopyToClipboard.vue";
import License from "@/components/License/License.vue";
import BasedOnViewer from "@/components/SchemaOrg/BasedOnViewer.vue";
import StatelessTags from "@/components/TagsMultiselect/StatelessTags.vue";
import UtcDate from "@/components/UtcDate.vue";

interface Props {
    workflowInfo: StoredWorkflowDetailed;
    embedded?: boolean;
}

const props = defineProps<Props>();

const userStore = useUserStore();

const gravatarSource = computed(
    () => `https://secure.gravatar.com/avatar/${props.workflowInfo?.email_hash}?d=identicon`,
);

const publishedByUser = computed(() => `/workflows/list_published?owner=${props.workflowInfo?.owner}`);

const relativeLink = computed(() => {
    return `/published/workflow?id=${props.workflowInfo.id}`;
});

const fullLink = computed(() => {
    return getFullAppUrl(relativeLink.value.substring(1));
});

const userOwned = computed(() => {
    return userStore.matchesCurrentUsername(props.workflowInfo.owner);
});

const owner = computed(() => {
    if (props.workflowInfo?.creator_deleted) {
        return "Archived author";
    }
    return props.workflowInfo.owner;
});

function hasDoi() {
    if (props.workflowInfo.doi && props.workflowInfo.doi.length > 0) {
        return true;
    } else {
        return false;
    }
}
</script>

<template>
    <aside class="workflow-information">
        <hgroup>
            <Heading v-localize h2 size="lg" class="mb-0">About This Workflow</Heading>
            <span class="ml-2">
                <span data-description="workflow name"> {{ workflowInfo.name }} </span> - Version
                {{ workflowInfo.version + 1 }}
            </span>
        </hgroup>

        <div class="workflow-info-box">
            <hgroup class="mb-2">
                <Heading v-localize h3 size="md" class="mb-0">Author</Heading>
                <span class="ml-2">{{ owner }}</span>
            </hgroup>

            <img alt="User Avatar" :src="gravatarSource" class="mb-2" />

            <RouterLink
                v-if="!props.workflowInfo?.creator_deleted"
                :to="publishedByUser"
                :target="props.embedded ? '_blank' : ''">
                All published Workflows by {{ workflowInfo.owner }}
            </RouterLink>
        </div>

        <div v-if="workflowInfo?.creator" class="workflow-info-box">
            <Heading v-localize h3 size="md" class="mb-0">Creators</Heading>

            <ul class="list-unstyled mb-0">
                <li v-for="(creator, index) in workflowInfo.creator" :key="index">
                    <FontAwesomeIcon v-if="creator.class === 'Person'" :icon="faUser" />
                    <FontAwesomeIcon v-if="creator.class === 'Organization'" :icon="faBuilding" />
                    {{ creator.name }}
                </li>
            </ul>
        </div>

        <div v-if="workflowInfo.is_based_on?.length" class="workflow-info-box" data-description="workflow based on">
            <Heading v-localize h3 size="md" class="mb-0">Based On</Heading>

            <ul class="list-unstyled mb-0">
                <li v-for="(work, index) in workflowInfo.is_based_on" :key="index">
                    <BasedOnViewer :work="work" />
                </li>
            </ul>
        </div>

        <div class="workflow-info-box">
            <Heading v-localize h3 size="md" class="mb-0">Description</Heading>

            <p v-if="workflowInfo.annotation" class="mb-0">
                {{ workflowInfo.annotation }}
            </p>
            <p v-else class="mb-0">This Workflow has no description.</p>
        </div>

        <div v-if="workflowInfo?.tags" class="workflow-info-box">
            <Heading v-localize h3 size="md" class="mb-0">Tags</Heading>

            <StatelessTags class="tags mt-2" :model-value="workflowInfo.tags" disabled />
        </div>

        <div v-if="hasDoi()" class="workflow-info-box">
            <Heading h3 size="md" class="mb-0">DOI</Heading>
            <span v-for="doi in workflowInfo?.doi" :key="doi"> {{ doi }}<br /> </span>
        </div>

        <div class="workflow-info-box">
            <Heading v-localize h3 size="md" class="mb-0">License</Heading>

            <License v-if="workflowInfo.license" :license-id="workflowInfo.license" />
            <span v-else>No License specified</span>
        </div>

        <div class="workflow-info-box">
            <Heading v-localize h3 size="md" class="mb-0">Last Updated</Heading>

            <UtcDate :date="workflowInfo.update_time" mode="pretty" />
        </div>

        <div v-if="!props.embedded && (workflowInfo.published || userOwned)" class="workflow-info-box">
            <Heading v-localize h3 size="md" class="mb-0">Sharing</Heading>

            <span v-if="workflowInfo.published">
                Use the following link to share preview of this workflow:

                <a :href="fullLink" target="_blank">{{ fullLink }}</a>
                <CopyToClipboard message="Link copied to clipboard" :text="fullLink" title="Copy link" />. Manage
                sharing settings <RouterLink :to="`/workflows/sharing?id=${workflowInfo.id}`">here</RouterLink>.
            </span>

            <span v-else-if="userOwned">
                This workflow is not published and cannot be shared.
                <RouterLink :to="`/workflows/sharing?id=${workflowInfo.id}`">Publish this workflow</RouterLink>
            </span>
        </div>
    </aside>
</template>

<style scoped lang="scss">
.workflow-information {
    flex-grow: 1;
    display: flex;
    flex-direction: column;
    gap: 0.5rem;
    align-items: flex-start;
    justify-content: flex-start;
    align-self: flex-start;
    overflow-y: scroll;

    .workflow-info-box {
        display: flex;
        flex-direction: column;
        align-items: flex-start;
    }
}
</style>
