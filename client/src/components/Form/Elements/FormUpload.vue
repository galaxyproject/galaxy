<script setup>
import { faSpinner } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { BFormFile } from "bootstrap-vue";
import { computed, ref } from "vue";

import localize from "@/utils/localization";

const props = defineProps({
    /** Id of the file input, for the field's `<label for>` */
    id: {
        type: String,
        default: undefined,
    },
    modelValue: {
        required: true,
    },
});
const file = ref(null);
const waiting = ref(false);

const emit = defineEmits(["update:modelValue"]);

const currentValue = computed({
    get() {
        return props.modelValue;
    },
    set(newValue) {
        emit("update:modelValue", newValue);
    },
});

function readFile() {
    var reader = new FileReader();
    if (file.value) {
        waiting.value = true;
        reader.onload = () => {
            currentValue.value = reader.result;
            waiting.value = false;
        };
        reader.readAsText(file.value);
    }
}
</script>

<template>
    <div>
        <BFormFile :id="id" v-model="file" class="mb-1" @input="readFile" />
        <div v-if="waiting">
            <FontAwesomeIcon :icon="faSpinner" spin />
            Uploading File...
        </div>
        <textarea
            v-show="currentValue"
            v-model="currentValue"
            class="ui-textarea"
            :aria-label="localize('File contents')"
            disabled />
    </div>
</template>
