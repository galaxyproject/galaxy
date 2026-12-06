<template>
    <div class="overflow-auto h-100 p-1" @scroll="onScroll">
        <div v-if="error" class="alert alert-danger">{{ error }}</div>
        <div v-else>
            <BInputGroup class="mb-3">
                <GFormInput
                    id="toolshed-repo-search"
                    :model-value="queryInput"
                    placeholder="Search Repositories"
                    @change="onChange"
                    @keydown.esc="setQuery()"
                    @update:model-value="onInput" />
                <BInputGroupAppend>
                    <GButton
                        class="toolshed-clear-button"
                        tooltip
                        :aria-label="titleClearSearch"
                        :title="titleClearSearch"
                        @click="setQuery()">
                        <i class="fa fa-times" />
                    </GButton>
                </BInputGroupAppend>
            </BInputGroup>
            <GRadioGroup v-model="tabValue" class="mb-3" :aria-label="titleTabs" :options="tabOptions" />
            <div v-if="tabValue">
                <SearchList :query="query" :scrolled="scrolled" @onQuery="setQuery" @onError="setError" />
            </div>
            <div v-else>
                <InstalledList :filter="queryInput" @onQuery="setQuery" />
            </div>
        </div>
    </div>
</template>
<script>
import { BInputGroup, BInputGroupAppend } from "bootstrap-vue";

import _l from "@/utils/localization";

import InstalledList from "./InstalledList/Index.vue";
import SearchList from "./SearchList/Index.vue";
import GFormInput from "@/components/BaseComponents/Form/GFormInput.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GRadioGroup from "@/components/BaseComponents/GRadioGroup.vue";

export default {
    components: {
        BInputGroup,
        BInputGroupAppend,
        GButton,
        GFormInput,
        GRadioGroup,
        SearchList,
        InstalledList,
    },
    data() {
        return {
            queryInput: null,
            queryDelay: 1000,
            queryTimer: null,
            queryLength: 3,
            query: null,
            scrolled: false,
            loading: false,
            total: 0,
            error: null,
            tabValue: true,
            tabOptions: [
                { text: "Search All", value: true },
                { text: "Installed Only", value: false },
            ],
            titleClearSearch: _l("clear search (esc)"),
            titleTabs: _l("Repositories to list"),
        };
    },
    computed: {
        queryEmpty() {
            return !this.query || this.query.length < this.queryLength;
        },
    },
    methods: {
        clearTimer() {
            if (this.queryTimer) {
                clearTimeout(this.queryTimer);
            }
        },
        delayQuery(query) {
            this.clearTimer();
            if (query) {
                this.queryTimer = setTimeout(() => {
                    this.setQuery(query);
                }, this.queryDelay);
            } else {
                this.setQuery(query);
            }
        },
        onChange(event) {
            this.setQuery(event.target.value);
        },
        onInput(value) {
            this.queryInput = value;
            this.delayQuery(value);
        },
        setError(error) {
            this.error = error;
        },
        setQuery(query) {
            this.clearTimer();
            this.query = this.queryInput = query;
        },
        onScroll({ target: { scrollTop, clientHeight, scrollHeight } }) {
            this.scrolled = scrollTop + clientHeight >= scrollHeight;
        },
    },
};
</script>

<style scoped lang="scss">
// The button renders its tooltip inside itself, so the input group's overflow: hidden would clip it
.input-group-append .toolshed-clear-button {
    overflow: visible;
}
</style>
