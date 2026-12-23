<script setup lang="ts">
import { faCopy, faDownload } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { BCard, BNav, BNavItem } from "bootstrap-vue";
import { computed, onMounted, onUpdated, ref, toRef, watch } from "vue";

import { getCitations } from "@/components/Citation/services";
import { useConfig } from "@/composables/config";
import { useHistoryBreadCrumbsTo } from "@/composables/historyBreadcrumbs";
import { copy } from "@/utils/clipboard";
import { errorMessageAsString } from "@/utils/simple-error";

import type { Citation } from ".";
import { Cite } from "./cite";

import GAlert from "@/components/BaseComponents/GAlert.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GCollapse from "@/components/BaseComponents/GCollapse.vue";
import CitationItem from "@/components/Citation/CitationItem.vue";
import BreadcrumbHeading from "@/components/Common/BreadcrumbHeading.vue";
import LoadingSpan from "@/components/LoadingSpan.vue";

const outputFormats = Object.freeze({
    CITATION: "bibliography",
    BIBTEX: "bibtex",
    RAW: "raw",
});

interface Props {
    id: string;
    source: string;
    simple?: boolean;
    /** More references may still be added. They are fetched again once this turns false. */
    updating?: boolean;
}

const props = withDefaults(defineProps<Props>(), {
    simple: false,
    updating: false,
});

const { config } = useConfig();

const emit = defineEmits(["rendered", "show", "shown", "hide", "hidden"]);

const outputFormat = ref<string>(outputFormats.CITATION);
const fetchedCitations = ref<Citation[]>([]);
const warnings = ref<string[]>([]);
const isLoading = ref<boolean>(true);
const hasLoaded = ref(false);
const loadError = ref("");
const isUpdating = ref(false);
const citationsOpen = ref(false);

onUpdated(() => {
    emit("rendered");
});

let latestRequest = 0;

/** Fetches the references, and keeps those loaded before if that fails */
async function loadCitations() {
    const request = ++latestRequest;
    isUpdating.value = hasLoaded.value;
    try {
        const result = await getCitations(props.source, props.id);
        if (request === latestRequest) {
            fetchedCitations.value = result.citations;
            warnings.value = result.warnings;
            hasLoaded.value = true;
            loadError.value = "";
        }
    } catch (e) {
        if (request === latestRequest) {
            loadError.value = errorMessageAsString(e);
        }
    } finally {
        if (request === latestRequest) {
            isLoading.value = false;
            isUpdating.value = false;
        }
    }
}

onMounted(loadCitations);
watch(
    () => props.updating,
    (updating, wasUpdating) => {
        if (wasUpdating && !updating) {
            loadCitations();
        }
    },
);

const historyId = toRef(props, "id");
const { breadcrumbItems } = useHistoryBreadCrumbsTo(historyId, "Citations");

/** The fetched Citations in addition to the Galaxy citation from config */
const citations = computed<Citation[]>(() => {
    const allCitations = [...fetchedCitations.value];

    if (!config.value?.citation_bibtex) {
        return allCitations;
    }

    try {
        const cite = new Cite(config.value.citation_bibtex);
        const galaxyCitation = { raw: config.value.citation_bibtex, cite };
        return [galaxyCitation, ...allCitations];
    } catch (err) {
        console.warn("Error parsing Galaxy BibTeX citation:", config.value.citation_bibtex, err);
        return allCitations;
    }
});

function copyBibtex() {
    const text = citationsToBibtexAsText();
    copy(text, "References copied to your clipboard as BibTeX");
}

function copyAPA() {
    let text = "";
    citations.value.forEach((citation) => {
        const cite = citation.cite;
        const apa = cite.format("bibliography", {
            format: "text",
            template: "apa",
            lang: "en-US",
        });
        text += apa + "\n\n";
    });
    copy(text, "References copied to your clipboard as APA");
}

function downloadBibtex() {
    const text = citationsToBibtexAsText();
    const blob = new Blob([text], { type: "text/plain" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "citations.bib";
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
}

function citationsToBibtexAsText() {
    let text = "";
    citations.value.forEach((citation) => {
        const cite = citation.cite;
        const bibtex = cite.format("bibtex", {
            format: "text",
            template: "bibtex",
            lang: "en-US",
        });
        text += bibtex;
    });
    return text;
}
</script>

<template>
    <div>
        <BreadcrumbHeading v-if="source === 'histories'" :items="breadcrumbItems" />

        <div v-if="isLoading" class="text-center">
            <LoadingSpan message="Loading references" />
        </div>
        <GAlert v-if="loadError" variant="danger" show>
            {{ hasLoaded ? "Failed to update the references, some may be missing" : "Failed to load the references" }}:
            {{ loadError }}
        </GAlert>
        <GAlert v-if="isUpdating" variant="info" show>
            <LoadingSpan message="Updating references" />
        </GAlert>
        <div v-if="hasLoaded">
            <BCard v-if="!simple" class="citation-card" header-tag="nav">
                <template v-slot:header>
                    <BNav card-header tabs>
                        <BNavItem
                            data-description="citations apa tab"
                            :active="outputFormat === outputFormats.CITATION"
                            @click="outputFormat = outputFormats.CITATION">
                            References (APA)
                        </BNavItem>

                        <BNavItem
                            data-description="citations bibtex tab"
                            :active="outputFormat === outputFormats.BIBTEX"
                            @click="outputFormat = outputFormats.BIBTEX">
                            BibTeX
                        </BNavItem>
                    </BNav>
                    <GButton
                        v-if="outputFormat === outputFormats.CITATION"
                        v-g-tooltip.hover
                        title="Copy all references as APA"
                        transparent
                        icon-only
                        size="small"
                        class="copy-citation-btn"
                        @click="copyAPA">
                        <FontAwesomeIcon :icon="faCopy" />
                    </GButton>
                    <div v-if="outputFormat === outputFormats.BIBTEX" class="bibtex-actions">
                        <GButton
                            v-g-tooltip.hover
                            title="Copy all references as BibTeX"
                            transparent
                            icon-only
                            size="small"
                            class="copy-bibtex-btn"
                            @click="copyBibtex">
                            <FontAwesomeIcon :icon="faCopy" />
                        </GButton>
                        <GButton
                            v-g-tooltip.hover
                            title="Download references as .bib file"
                            transparent
                            icon-only
                            size="small"
                            class="download-bibtex-btn"
                            @click="downloadBibtex">
                            <FontAwesomeIcon :icon="faDownload" />
                        </GButton>
                    </div>
                </template>

                <div v-if="source === 'histories' || source === 'invocations'" class="infomessage">
                    <!-- eslint-disable-next-line vue/no-restricted-syntax -- citations_export_message_html only comes from the operator's galaxy.yml -->
                    <div v-no-sanitize-html="config?.citations_export_message_html"></div>
                </div>

                <GAlert v-if="warnings.length > 0" variant="warning" show>
                    <ul class="mb-0">
                        <li v-for="(warning, idx) in warnings" :key="idx">{{ warning }}</li>
                    </ul>
                </GAlert>

                <div class="citations-formatted">
                    <CitationItem
                        v-for="(citation, index) in citations"
                        :key="index"
                        class="formatted-reference"
                        :citation="citation"
                        :output-format="outputFormat" />
                </div>
            </BCard>
            <div v-else-if="citations.length">
                <GButton color="blue" @click="citationsOpen = !citationsOpen">References</GButton>

                <GCollapse
                    v-model="citationsOpen"
                    class="mt-2"
                    @show="$emit('show')"
                    @shown="$emit('shown')"
                    @hide="$emit('hide')"
                    @hidden="$emit('hidden')">
                    <BCard>
                        <CitationItem
                            v-for="(citation, index) in citations"
                            :key="index"
                            class="formatted-reference"
                            :citation="citation"
                            :output-format="outputFormat" />
                    </BCard>
                </GCollapse>
            </div>
        </div>
    </div>
</template>

<style scoped lang="scss">
// BCard renders the header, so scoped styles only reach it with :deep
.citation-card :deep(.card-header) {
    display: flex;
    justify-content: space-between;
    align-items: center;
}
.citation-card .card-header .nav-tabs {
    margin-bottom: -0.75rem !important;
}
.formatted-reference {
    margin-bottom: 0.5rem;
}
.copy-citation-btn {
    margin-left: auto;
    padding: 0.25rem 0.5rem;
}
.bibtex-actions {
    margin-left: auto;
    display: flex;
    gap: 0.25rem;
}
.copy-bibtex-btn,
.download-bibtex-btn {
    padding: 0.25rem 0.5rem;
}
</style>
