<script setup lang="ts">
import { faEye, faEyeSlash } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { computed } from "vue";

import type { ToolOutputActions, ToolOutputPreview } from "@/api/tools";
import localize from "@/utils/localization";
import { pluralize } from "@/utils/strings";

import StatelessTags from "../TagsMultiselect/StatelessTags.vue";
import GFormInput from "@/components/BaseComponents/Form/GFormInput.vue";
import GBadge from "@/components/BaseComponents/GBadge.vue";
import GButton from "@/components/BaseComponents/GButton.vue";

const props = defineProps<{
    output: ToolOutputPreview;
    actions?: ToolOutputActions;
}>();

const emit = defineEmits<{
    (e: "update", outputName: string, actions: ToolOutputActions): void;
}>();

const elementId = computed(() => `tool-form-output-${props.output.name}`);
const renameId = computed(() => `${elementId.value}-rename`);
const addTagsId = computed(() => `${elementId.value}-add-tags`);
const removeTagsId = computed(() => `${elementId.value}-remove-tags`);
const removeTagsHelpId = computed(() => `${removeTagsId.value}-help`);
const hideId = computed(() => `${elementId.value}-hide`);

const details = computed(() => {
    const output = props.output;
    const parts: string[] = [];
    if (output.label) {
        parts.push(`${localize("Default name:")} ${output.label}`);
    }
    if (output.collection_type) {
        parts.push(output.collection_type);
        if (output.element_count !== null && output.element_count !== undefined) {
            parts.push(`${output.element_count} ${pluralize(output.element_count, "element")}`);
        }
    }
    if (output.format) {
        parts.push(output.format);
    } else if (output.output_type === "parameter") {
        parts.push(localize("parameter value"));
    } else {
        parts.push(localize("datatype set when the job runs"));
    }
    if (output.dynamic) {
        parts.push(localize("datasets found when the job runs"));
    }
    return parts.join(" · ");
});

const removeTagsHelp = localize("Tags the output would get from its inputs, e.g. name: tags, that it should not keep");

const renameLabel = computed(() => `${localize("New name for")} ${props.output.name}`);

const rename = computed({
    get: () => props.actions?.rename ?? "",
    set: (value: string | null) => update({ rename: value || null }),
});

const addTags = computed(() => props.actions?.add_tags ?? []);

const removeTags = computed(() => props.actions?.remove_tags ?? []);

const hidden = computed(() => props.output.hidden || (props.actions?.hide ?? false));

const hideTitle = computed(() => {
    if (props.output.hidden) {
        return localize("The tool hides this output");
    }
    // A mapped-over run hides its output collection when it creates it.
    if (props.output.mapped_over) {
        return hidden.value
            ? localize("Hidden when the collection is created, click to show")
            : localize("Hide the collection when it is created");
    }
    return hidden.value
        ? localize("Hidden once the job finishes, click to show")
        : localize("Hide once the job finishes");
});

const hideIcon = computed(() => (hidden.value ? faEyeSlash : faEye));

// The Outputs section only keeps the actions of outputs that have changes.
const changed = computed(() => Boolean(props.actions));

function update(changes: Partial<ToolOutputActions>) {
    const current: ToolOutputActions = {
        rename: props.actions?.rename ?? null,
        add_tags: addTags.value,
        remove_tags: removeTags.value,
        hide: props.actions?.hide ?? false,
    };
    emit("update", props.output.name, { ...current, ...changes });
}

function onToggleHide() {
    update({ hide: !hidden.value });
}

function onAddTags(tags: string[]) {
    update({ add_tags: tags });
}

function onRemoveTags(tags: string[]) {
    update({ remove_tags: tags });
}

function onReset() {
    emit("update", props.output.name, { rename: null, add_tags: [], remove_tags: [], hide: false });
}
</script>

<template>
    <div class="tool-form-output" :class="{ changed }" :data-output-name="props.output.name">
        <div class="d-flex align-items-start">
            <div class="flex-grow-1">
                <span class="font-weight-bold text-monospace text-break mr-2" data-description="output title">{{
                    props.output.name
                }}</span>
                <GBadge v-if="changed" class="mr-2" data-description="output changed">{{ localize("Changed") }}</GBadge>
                <span class="text-muted small" data-description="output details">{{ details }}</span>
            </div>
            <GButton
                v-if="changed"
                class="ml-2"
                size="small"
                transparent
                tooltip
                :title="localize('Undo the changes to this output')"
                data-description="output reset"
                @click="onReset">
                {{ localize("Reset") }}
            </GButton>
            <GButton
                :id="hideId"
                class="ml-2 px-1"
                size="small"
                transparent
                tooltip
                :title="hideTitle"
                :pressed="hidden"
                :disabled="props.output.hidden"
                data-description="output hide"
                @click="onToggleHide">
                <FontAwesomeIcon :icon="hideIcon" fixed-width />
            </GButton>
        </div>
        <div class="d-flex flex-wrap align-items-center output-controls">
            <GFormInput
                :id="renameId"
                v-model="rename"
                class="output-rename"
                size="small"
                maxlength="255"
                :placeholder="localize('New name (optional)')"
                :aria-label="renameLabel" />
            <div :id="addTagsId" :aria-label="localize('Tags to add')" role="group">
                <StatelessTags
                    inline
                    :model-value="addTags"
                    :placeholder="localize('Add tags')"
                    @update:model-value="onAddTags" />
            </div>
            <div
                :id="removeTagsId"
                v-g-tooltip.hover
                :title="removeTagsHelp"
                :aria-label="localize('Tags to remove')"
                :aria-describedby="removeTagsHelpId"
                role="group">
                <span :id="removeTagsHelpId" class="sr-only">{{ removeTagsHelp }}</span>
                <StatelessTags
                    inline
                    :model-value="removeTags"
                    :placeholder="localize('Remove tags')"
                    @update:model-value="onRemoveTags" />
            </div>
        </div>
    </div>
</template>

<style scoped>
.tool-form-output {
    padding: 0.5rem 0.5rem 0.5rem 0.75rem;
    border-left: 3px solid transparent;
}

.tool-form-output.changed {
    border-left-color: var(--color-blue-600);
    background-color: var(--color-blue-100);
}

.tool-form-output + .tool-form-output {
    border-top: 1px solid var(--color-grey-200);
}

.output-controls {
    gap: 0.25rem 0.75rem;
    margin-top: 0.25rem;
}

.output-rename {
    flex: 0 1 22rem;
    min-width: 12rem;
}
</style>
