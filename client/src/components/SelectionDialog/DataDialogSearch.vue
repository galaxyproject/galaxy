<script setup lang="ts">
import { faTimes } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { watchDebounced } from "@vueuse/core";
import { BInputGroup, BInputGroupAppend } from "bootstrap-vue";
import { computed, ref, watch } from "vue";

import GFormInput from "@/components/BaseComponents/Form/GFormInput.vue";
import GButton from "@/components/BaseComponents/GButton.vue";

interface Props {
    modelValue: string;
    title?: string;
}

const props = withDefaults(defineProps<Props>(), {
    title: "",
});

const emit = defineEmits<{
    (e: "update:modelValue", value: string): void;
}>();

const text = ref(props.modelValue);

watch(
    () => props.modelValue,
    (value) => (text.value = value),
);

function applyFilter() {
    if (text.value !== props.modelValue) {
        emit("update:modelValue", text.value);
    }
}

// Typing waits 500ms before filtering; a change (Enter or blur) filters at once
watchDebounced(text, applyFilter, { debounce: 500 });

const placeholder = computed(() => `search ${props.title.toLowerCase()}`);

function reset() {
    text.value = "";
    applyFilter();
}
</script>

<template>
    <BInputGroup class="w-100">
        <GFormInput v-model="text" :placeholder="placeholder" :aria-label="placeholder" @change="applyFilter" />
        <BInputGroupAppend>
            <GButton aria-label="Clear search" :disabled="!text" @click="reset"
                ><FontAwesomeIcon :icon="faTimes"
            /></GButton>
        </BInputGroupAppend>
    </BInputGroup>
</template>
