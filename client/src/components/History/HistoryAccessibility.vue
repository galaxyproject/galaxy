<script setup lang="ts">
import { faExclamation, faLock, faShareAlt, faUserLock } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { ref } from "vue";

import { useHistoryBreadCrumbsToForProps } from "@/composables/historyBreadcrumbs";
import { useHistoryStore } from "@/stores/historyStore";
import localize from "@/utils/localization";

import PortletSection from "../Common/PortletSection.vue";
import SharingPage from "../Sharing/SharingPage.vue";
import HistoryDatasetPermissions from "./HistoryDatasetPermissions.vue";
import HistoryMakePrivate from "./HistoryMakePrivate.vue";
import GBadge from "@/components/BaseComponents/GBadge.vue";
import GTab from "@/components/BaseComponents/GTab.vue";
import GTabs from "@/components/BaseComponents/GTabs.vue";
import BreadcrumbHeading from "@/components/Common/BreadcrumbHeading.vue";

const props = defineProps<{
    historyId: string;
}>();

const historyStore = useHistoryStore();

/** This boolean is used to trigger lazy loading (refresh) of other tabs when history privacy has changed. */
const historyPrivacyChanged = ref(false);

/** Once the history is made private, this boolean is used to notify the user if sharing status has also changed or not. */
const sharingStatusChanged = ref(false);

const { breadcrumbItems } = useHistoryBreadCrumbsToForProps(props, "Share & Manage Access");

function historyMadePrivate(hasSharingStatusChanged: boolean) {
    sharingStatusChanged.value = hasSharingStatusChanged;
    historyPrivacyChanged.value = true;
}

function openSharingTab() {
    historyPrivacyChanged.value = false;
    sharingStatusChanged.value = false;
}
</script>

<template>
    <div aria-labelledby="history-sharing-heading">
        <BreadcrumbHeading :items="breadcrumbItems" />

        <GTabs class="mt-3">
            <GTab id="history-sharing-tab" :lazy="historyPrivacyChanged" @click="openSharingTab">
                <template v-slot:title>
                    <FontAwesomeIcon :icon="faShareAlt" class="mr-1" />
                    {{ localize("Share or Publish") }}
                    <GBadge
                        v-if="sharingStatusChanged"
                        v-g-tooltip.hover
                        class="ml-1"
                        :title="localize('Sharing status for this history has changed.')"
                        variant="primary">
                        <FontAwesomeIcon :icon="faExclamation" />
                    </GBadge>
                </template>

                <PortletSection :icon="faShareAlt">
                    <template v-slot:title>
                        {{ localize("Share or publish history") }}
                        "{{ historyStore.getHistoryNameById(props.historyId) }}"
                    </template>

                    <SharingPage :id="props.historyId" plural-name="histories" model-class="History" no-heading />
                </PortletSection>
            </GTab>

            <GTab id="history-permissions-tab" :lazy="historyPrivacyChanged" @click="historyPrivacyChanged = false">
                <template v-slot:title>
                    <FontAwesomeIcon :icon="faUserLock" class="mr-1" />
                    {{ localize("Set Permissions") }}
                </template>

                <HistoryDatasetPermissions :history-id="props.historyId" no-redirect />
            </GTab>

            <GTab id="history-make-private-tab">
                <template v-slot:title>
                    <FontAwesomeIcon :icon="faLock" class="mr-1" />
                    {{ localize("Make Private") }}
                </template>

                <HistoryMakePrivate :history-id="props.historyId" @history-made-private="historyMadePrivate" />
            </GTab>
        </GTabs>
    </div>
</template>
