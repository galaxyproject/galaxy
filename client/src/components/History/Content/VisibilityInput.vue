<script setup lang="ts">
import { computed } from "vue";

import type { HistoryItemSummary } from "@/api";
import localize from "@/utils/localization";

import FormElement from "@/components/Form/FormElement.vue";

const props = withDefaults(
    defineProps<{
        item: HistoryItemSummary;
        /** The user's unsaved choice; the item's own visibility shows while there is none. */
        modelValue?: boolean;
    }>(),
    // Vue turns an absent boolean prop into false otherwise
    { modelValue: undefined },
);

const emit = defineEmits<{
    (e: "update:modelValue", visible: boolean): void;
}>();

const help = computed(() =>
    props.item.history_content_type === "dataset"
        ? "Hidden datasets stay in the history and can be shown again at any time."
        : "Hidden collections stay in the history and can be shown again at any time.",
);
</script>

<template>
    <FormElement
        id="visible"
        type="boolean"
        :title="localize('Show in history')"
        :help="localize(help)"
        :model-value="props.modelValue ?? props.item.visible"
        @update:model-value="emit('update:modelValue', Boolean($event))" />
</template>
