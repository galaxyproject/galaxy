<script setup lang="ts">
import { faEdit, type IconDefinition } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { computed, onMounted, ref, watch } from "vue";

import { parseMarkdown } from "./parse";
import type { MarkdownConfig } from "./types";

import GAlert from "@/components/BaseComponents/GAlert.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import Heading from "@/components/Common/Heading.vue";
import LoadingSpan from "@/components/LoadingSpan.vue";
import SectionWrapper from "@/components/Markdown/Sections/SectionWrapper.vue";
import StsDownloadButton from "@/components/StsDownloadButton.vue";

const props = defineProps<{
    markdownConfig: MarkdownConfig;
    enable_beta_markdown_export?: boolean;
    downloadEndpoint: string;
    readOnly?: boolean;
    exportLink?: string;
    showIdentifier?: boolean;
    noHeading?: boolean;
    editButtonConfig?: { tooltip?: string; icon?: IconDefinition; label: string; disabled?: boolean };
}>();

const emit = defineEmits<{
    (e: "onEdit"): void;
}>();

// Refs and data
const markdownObjects = ref<any[]>([]);
const markdownErrors = ref<any[]>([]);
const loading = ref(true);

// Computed properties
const effectiveExportLink = computed(() => (props.enable_beta_markdown_export ? props.exportLink : null));

const updateTime = computed(() => {
    const generateTime = props.markdownConfig.update_time;
    if (generateTime) {
        const formattedTime = generateTime.endsWith("Z") ? generateTime : `${generateTime}Z`;
        const date = new Date(formattedTime);
        return date.toLocaleString("default", {
            day: "numeric",
            month: "long",
            year: "numeric",
            hour: "numeric",
            minute: "numeric",
            timeZone: "UTC",
            timeZoneName: "short",
        });
    }
    return "";
});

const pageTitle = computed(() => {
    return props.markdownConfig.title || props.markdownConfig.model_class;
});

// Methods
function initConfig() {
    const config = props.markdownConfig;
    if (Object.keys(config).length) {
        const markdown = config.content || config.markdown || "";
        markdownErrors.value = config.errors || [];
        markdownObjects.value = parseMarkdown(markdown);
        loading.value = false;
    }
}

// Watchers
watch(() => props.markdownConfig, initConfig);

// Lifecycle hooks
onMounted(() => {
    initConfig();
});
</script>

<template>
    <div class="markdown-wrapper px-2">
        <LoadingSpan v-if="loading" />
        <div v-else class="d-flex flex-column">
            <div class="markdown-header d-flex flex-column sticky-top bg-white">
                <div class="markdown-header-row d-flex">
                    <Heading v-if="!props.noHeading" h1 separator inline size="md" class="flex-grow-1">
                        <slot name="heading">
                            {{ pageTitle }}
                        </slot>
                    </Heading>
                    <div class="markdown-header-actions">
                        <slot name="extra-actions" />

                        <StsDownloadButton
                            v-if="effectiveExportLink"
                            class="markdown-pdf-export"
                            :fallback-url="exportLink"
                            :download-endpoint="downloadEndpoint"
                            size="small"
                            title="Generate PDF"
                            color="blue"
                            outline />

                        <GButton
                            v-if="!readOnly"
                            tooltip
                            class="markdown-edit"
                            size="small"
                            :title="editButtonConfig?.tooltip || 'Edit Markdown'"
                            :disabled="editButtonConfig?.disabled"
                            outline
                            color="blue"
                            @click="emit('onEdit')">
                            {{ editButtonConfig?.label || "Edit" }}
                            <FontAwesomeIcon :icon="editButtonConfig?.icon || faEdit" />
                        </GButton>
                    </div>
                </div>
            </div>
            <div class="flex-grow-1 w-100 mx-auto position-relative">
                <GAlert v-if="markdownErrors.length > 0" variant="warning" show>
                    <div v-for="(obj, index) in markdownErrors" :key="index" class="mb-1">
                        <h2 class="h-text">{{ obj.error || "Error" }}</h2>
                        {{ obj.line }}
                    </div>
                </GAlert>
                <div v-for="(obj, index) in markdownObjects" :key="index" class="markdown-component">
                    <SectionWrapper :name="obj.name" :content="obj.content" />
                </div>
                <div class="markdown-scroll-overlay" />
            </div>
            <div class="d-flex justify-content-between p-1">
                <small v-if="updateTime" class="text-break">Last updated on {{ updateTime }}</small>
                <small class="text-break">Identifier: {{ markdownConfig.id }}</small>
            </div>
        </div>
    </div>
</template>

<style scoped lang="scss">
@import "@/style/scss/_breakpoints.scss";

// Beside the actions a phone leaves the heading a column a few letters wide, and a
// header that stays in view costs the document two rows of a short screen.
@include compact-viewport {
    .markdown-header {
        position: static;
    }

    .markdown-header-row {
        flex-wrap: wrap;
        row-gap: 0.25rem;
    }

    .markdown-header-actions {
        margin-left: auto;
    }
}

.markdown-scroll-overlay {
    background: transparent;
    height: 100%;
    position: absolute;
    right: 0;
    top: 0;
    width: 0.5rem;
}
</style>
