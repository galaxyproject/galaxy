<template>
    <div v-if="currentUser && history" class="history-view d-flex flex-column h-100">
        <BreadcrumbHeading :items="breadcrumbItems">
            <div class="d-flex flex-gapx-1">
                <GButton
                    v-if="userOwnsHistory"
                    color="blue"
                    :title="setAsCurrentTitle"
                    :disabled="isSetAsCurrentDisabled"
                    data-description="switch to history button"
                    @click="setCurrentHistory(history.id)">
                    Switch to this history
                </GButton>

                <GButton
                    v-if="canImportHistory"
                    color="blue"
                    title="Import this history"
                    data-description="import history button"
                    @click="showCopyModal = true">
                    <FontAwesomeIcon :icon="faFileImport" />
                    Import this history
                </GButton>

                <HistoryOptions :history="history" minimal />
            </div>
        </BreadcrumbHeading>

        <GAlert :show="copySuccess">
            History imported and is now your active history. <GLink :to="importedHistoryLink">View here</GLink>.
        </GAlert>

        <CollectionPanel
            v-if="selectedCollections.length && selectedCollections[0].history_id == id"
            v-model:selected-collections="selectedCollections"
            :history="history"
            :show-controls="false"
            @view-collection="onViewCollection" />
        <HistoryPanel v-else :history="history" filterable @view-collection="onViewCollection" />

        <CopyModal v-model:show-modal="showCopyModal" :history="history" @ok="copyOkay" />
    </div>
</template>

<script>
import { faFileImport } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { mapActions, mapState } from "pinia";

import { isAnonymousUser } from "@/api";
import { useHistoryStore } from "@/stores/historyStore";
import { useUserStore } from "@/stores/userStore";

import CollectionPanel from "./CurrentCollection/CollectionPanel.vue";
import HistoryPanel from "./CurrentHistory/HistoryPanel.vue";
import CopyModal from "./Modals/CopyModal.vue";
import GAlert from "@/components/BaseComponents/GAlert.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GLink from "@/components/BaseComponents/GLink.vue";
import BreadcrumbHeading from "@/components/Common/BreadcrumbHeading.vue";
import HistoryOptions from "@/components/History/HistoryOptions.vue";

export default {
    components: {
        GAlert,
        HistoryPanel,
        CollectionPanel,
        CopyModal,
        FontAwesomeIcon,
        GButton,
        GLink,
        BreadcrumbHeading,
        HistoryOptions,
    },
    props: {
        id: {
            type: String,
            required: true,
        },
    },
    data() {
        return {
            faFileImport,
            selectedCollections: [],
            copySuccess: false,
            showCopyModal: false,
        };
    },
    computed: {
        ...mapState(useUserStore, ["currentUser"]),
        ...mapState(useHistoryStore, ["getHistoryById", "currentHistory"]),
        breadcrumbItems() {
            return [
                { title: "Histories", to: "/histories/list" },
                {
                    title: this.history.name,
                    to: `/histories/view?id=${this.history.id}`,
                    superText: this.isCurrentHistory ? "current" : undefined,
                },
            ];
        },
        history() {
            return this.getHistoryById(this.id);
        },
        userOwnsHistory() {
            return this.currentUser.id == this.history.user_id;
        },
        isCurrentHistory() {
            return this.currentHistory?.id == this.history?.id;
        },
        isSetAsCurrentDisabled() {
            return this.isCurrentHistory;
        },
        setAsCurrentTitle() {
            if (this.isCurrentHistory) {
                return "This history is already your current history.";
            }
            return "Switch to this history";
        },
        canImportHistory() {
            return !this.userOwnsHistory && !this.history.purged;
        },
        importedHistoryLink() {
            return isAnonymousUser(this.currentUser) ? "/" : "/histories/list";
        },
    },
    created() {
        this.loadHistoryById(this.id);
    },
    methods: {
        ...mapActions(useHistoryStore, ["loadHistoryById", "setCurrentHistory"]),
        onViewCollection(collection) {
            this.selectedCollections = [...this.selectedCollections, collection];
        },
        copyOkay() {
            this.copySuccess = true;
        },
    },
};
</script>

<style scoped lang="scss">
@import "@/style/scss/_breakpoints.scss";

// On a phone the heading scrolls away with the history, which scrolls with the page.
@include compact-viewport {
    .history-view {
        height: auto !important;

        :deep(.history-layout),
        :deep(.dataset-collection-panel) {
            height: auto !important;
            overflow: visible;
        }
    }
}
</style>
