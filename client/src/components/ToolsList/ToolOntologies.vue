<script setup lang="ts">
import { faExternalLinkAlt, faFilter, faSortAlphaDown, faSortAlphaUp } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { computed, ref, watch } from "vue";

import { type ToolSection, useToolStore } from "@/stores/toolStore";
import { errorMessageAsString } from "@/utils/simple-error";

import { searchSections } from "../Panels/utilities";

import GFormInput from "../BaseComponents/Form/GFormInput.vue";
import ToolOntologyCard from "./ToolOntologyCard.vue";
import GAlert from "@/components/BaseComponents/GAlert.vue";
import GBadge from "@/components/BaseComponents/GBadge.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GDropdown from "@/components/BaseComponents/GDropdown.vue";
import GDropdownItem from "@/components/BaseComponents/GDropdownItem.vue";
import BreadcrumbHeading from "@/components/Common/BreadcrumbHeading.vue";
import DidYouMean from "@/components/Common/DidYouMean.vue";
import HelpText from "@/components/Help/HelpText.vue";
import ScrollList from "@/components/ScrollList/ScrollList.vue";

const toolStore = useToolStore();

const ontologiesFilter = ref("");
const filterInput = ref<InstanceType<typeof GFormInput> | null>(null);
const loading = ref(true);
const errorMessage = ref("");

const showing = ref<"operations" | "topics" | "all">("all");
const sortOrder = ref<"asc" | "desc">("asc");

const currentOffset = ref(0);

const breadcrumbItems = computed(() => [
    { title: "Discover Tools", to: "/tools/list" },
    { title: "EDAM Ontologies", to: "/tools/list/ontologies" },
]);

const validFilter = computed(() =>
    ontologiesFilter.value.trim().length >= 3 ? ontologiesFilter.value.trim() : undefined,
);
const edamOperations = computed(() => toolStore.panelSections("ontology:edam_operations"));
const edamTopics = computed(() => toolStore.panelSections("ontology:edam_topics"));

const filtered = computed<{
    sections: ToolSection[];
    closestTerm: string | null;
}>(() => {
    let ontologies;
    switch (showing.value) {
        case "topics":
            ontologies = Object.values(edamTopics.value);
            break;
        case "operations":
            ontologies = Object.values(edamOperations.value);
            break;
        default:
            ontologies = Object.values(edamOperations.value).concat(Object.values(edamTopics.value));
    }

    if (validFilter.value) {
        return searchSections(ontologies, validFilter.value);
    }

    const sorted = [...ontologies].sort((a, b) => {
        const nameA = a.name?.toLowerCase() ?? "";
        const nameB = b.name?.toLowerCase() ?? "";
        if (nameA < nameB) {
            return sortOrder.value === "asc" ? -1 : 1;
        }
        if (nameA > nameB) {
            return sortOrder.value === "asc" ? 1 : -1;
        }
        return 0;
    });
    return { sections: sorted, closestTerm: null };
});

const shownOntologies = computed(() => filtered.value.sections.slice(0, currentOffset.value));

/** A datalist for the search input, only rendered if the query is longer than 4 characters
 * _(otherwise it gets in the way)_.
 */
const ontologyDatalist = computed(() => {
    if (ontologiesFilter.value.length > 4) {
        switch (showing.value) {
            case "topics":
                return toolStore.sectionDatalist("ontology:edam_topics");
            case "operations":
                return toolStore.sectionDatalist("ontology:edam_operations");
            default:
                return toolStore
                    .sectionDatalist("ontology:edam_topics")
                    .concat(toolStore.sectionDatalist("ontology:edam_operations"));
        }
    }
    return [];
});

ensureOntologiesLoaded();

/** Ensures the two EDAM ontology tool panel views are in the store.
 *
 * _Note that the `toolStore` itself ensures a panel isn't loaded if it's already present in the state._
 */
async function ensureOntologiesLoaded() {
    try {
        await toolStore.fetchToolSections("ontology:edam_operations");
        await toolStore.fetchToolSections("ontology:edam_topics");
    } catch (error) {
        errorMessage.value = errorMessageAsString(error);
    } finally {
        loading.value = false;
    }
}

function changeSort() {
    if (sortOrder.value === "asc") {
        sortOrder.value = "desc";
    } else {
        sortOrder.value = "asc";
    }
}

function clearIfEsc(event: KeyboardEvent) {
    if (event.key === "Escape") {
        ontologiesFilter.value = "";
    }
}

/** The suggestion button unmounts once applied, so focus goes back to the filter input. */
function onSuggestionSelect(term: string) {
    ontologiesFilter.value = term;
    filterInput.value?.focus();
}

/** Since we can have a massive list of ontologies, we use this method to paginate */
async function loadMore(_: number, limit: number) {
    currentOffset.value += limit;

    return { items: shownOntologies.value, total: filtered.value.sections.length };
}

// As these variables change, reset the current offset to show first 20 results
watch([ontologiesFilter, sortOrder, showing], async () => {
    currentOffset.value = 20;
});
</script>

<template>
    <div class="d-flex flex-column">
        <div class="d-flex flex-column flex-gapy-1 mb-2">
            <BreadcrumbHeading :items="breadcrumbItems" />

            <GFormInput
                ref="filterInput"
                v-model="ontologiesFilter"
                placeholder="Filter ontologies"
                list="ontology-list-datalist"
                @keydown="clearIfEsc" />
            <datalist v-if="ontologyDatalist.length" id="ontology-list-datalist">
                <option v-for="data in ontologyDatalist" :key="data.value" :label="data.text" :value="data.text" />
            </datalist>

            <GAlert
                v-if="ontologiesFilter.trim() && !validFilter"
                show
                class="tool-ontologies-notice mb-0"
                variant="info">
                Search term is too short
            </GAlert>

            <DidYouMean
                :class="{ 'tool-ontologies-notice': filtered.closestTerm }"
                :term="filtered.closestTerm"
                @select="onSuggestionSelect" />

            <div class="d-flex justify-content-between align-items-center tool-ontologies-header">
                <div class="d-flex flex-gapx-1 align-items-center">
                    <HelpText uri="galaxy.tools.ontologies.description" text="What are EDAM Ontologies?" />

                    <GButton transparent href="https://edamontology.org/" target="_blank" inline icon-only>
                        <FontAwesomeIcon :icon="faExternalLinkAlt" />
                    </GButton>
                </div>

                <div class="d-flex flex-gapx-1 align-items-center">
                    <GBadge class="tool-ontologies-pill text-left" pill variant="outline-success">
                        <HelpText uri="galaxy.tools.ontologies.topic" text="What is an EDAM Topic?" />
                    </GBadge>
                    <GBadge class="tool-ontologies-pill text-left" pill variant="outline-info">
                        <HelpText uri="galaxy.tools.ontologies.operation" text="What is an EDAM Operation?" />
                    </GBadge>

                    <GDropdown block :disabled="loading" variant="link" toggle-class="text-decoration-none" size="sm">
                        <template v-slot:button-content>
                            <span class="sr-only">Choose whether to show operations, topics, or all</span>
                            <FontAwesomeIcon :icon="faFilter" />
                            <i v-if="showing === 'all'">Showing all Ontologies</i>
                            <span v-else-if="showing === 'topics'">Showing Topics Only</span>
                            <span v-else>Showing Operations Only</span>
                        </template>

                        <GDropdownItem @click="showing = 'all'">Show All Ontologies</GDropdownItem>
                        <GDropdownItem @click="showing = 'operations'">Show Operations Only</GDropdownItem>
                        <GDropdownItem @click="showing = 'topics'">Show Topics Only</GDropdownItem>
                    </GDropdown>

                    <GButton v-if="!validFilter" color="blue" outline @click="changeSort">
                        <FontAwesomeIcon :icon="sortOrder === 'asc' ? faSortAlphaDown : faSortAlphaUp" />
                        Sort
                    </GButton>
                </div>
            </div>
        </div>

        <GAlert v-if="errorMessage" show variant="danger">
            {{ errorMessage }}
        </GAlert>

        <div class="d-flex flex-column overflow-auto h-100">
            <ScrollList
                ref="root"
                :loader="loadMore"
                :item-key="(tool) => tool.id"
                :prop-items="shownOntologies"
                :prop-total-count="filtered.sections.length"
                :prop-busy="loading"
                name="ontology"
                name-plural="ontologies"
                :scroll-top-reset-key="`${ontologiesFilter}-${showing}-${sortOrder}`"
                show-count-in-footer>
                <template v-slot:item="{ item }">
                    <ToolOntologyCard :key="item.id" :ontology="item" routable />
                </template>
            </ScrollList>
        </div>
    </div>
</template>

<style lang="scss" scoped>
// A notice under the filter input sits 1rem below it, as in the tool panel: the column's row gap plus this margin
.tool-ontologies-notice {
    margin-top: calc(var(--spacing-4) - var(--spacing-1));
}

.tool-ontologies-header {
    :deep(.popper-element) {
        max-width: 70vw;
    }

    // The two help pills sit in a full toolbar row: at the badge default size the row wraps in the center panel
    .tool-ontologies-pill {
        font-size: 0.75em;
        // Lets the pill text wrap in a narrow center panel instead of overflowing the toolbar row (WCAG 1.4.10)
        white-space: normal;
    }
}
</style>
