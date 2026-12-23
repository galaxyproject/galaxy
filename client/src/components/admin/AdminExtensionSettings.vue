<script setup lang="ts">
import { computed, onMounted, ref } from "vue";

import { type components, GalaxyApi } from "@/api";
import { errorMessageAsString } from "@/utils/simple-error";

import GAlert from "@/components/BaseComponents/GAlert.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GSelect from "@/components/BaseComponents/GSelect.vue";
import LoadingSpan from "@/components/LoadingSpan.vue";

type AdminSettingsForm = components["schemas"]["AdminSettingsForm"];
type AdminSettingState = components["schemas"]["AdminSettingState"];

/** Value of the choice that removes an override. */
const USE_CONFIGURED = "";

const props = defineProps<{
    extensionId: string;
    itemId: string;
}>();

const form = ref<AdminSettingsForm | null>(null);
const selected = ref<Record<string, string>>({});
const errorMessage = ref<string | null>(null);
const saving = ref(false);
const saved = ref(false);

const path = computed(() => ({ extension_id: props.extensionId, item_id: props.itemId }));

function setForm(data: AdminSettingsForm) {
    form.value = data;
    selected.value = Object.fromEntries(data.settings.map((s) => [s.key, s.override ?? USE_CONFIGURED]));
}

function optionLabel(setting: AdminSettingState, value: string) {
    return setting.options.find((option) => option.value === value)?.label ?? value;
}

/** Describes what applies when there is no override. */
function configuredText(setting: AdminSettingState) {
    const configured = setting.configured_values;
    if (!configured) {
        return `Default value: ${optionLabel(setting, setting.default)}`;
    }
    if (configured.length === 0) {
        return "No job runner in the job configuration uses this setting.";
    }
    const distinct = new Set(configured.map((c) => c.value));
    if (distinct.size === 1) {
        return `Configured value: ${optionLabel(setting, configured[0]!.value)}`;
    }
    return `Configured values: ${configured.map((c) => `${optionLabel(setting, c.value)} (${c.runner_id})`).join(", ")}`;
}

function selectOptions(setting: AdminSettingState) {
    return [
        { value: USE_CONFIGURED, text: "Use configured value" },
        ...setting.options.map((option) => ({ value: option.value, text: option.label })),
    ];
}

async function load() {
    try {
        const { data, error } = await GalaxyApi().GET("/api/admin/extensions/{extension_id}/items/{item_id}/settings", {
            params: { path: path.value },
        });
        if (error) {
            errorMessage.value = errorMessageAsString(error);
        } else {
            setForm(data);
        }
    } catch (e) {
        errorMessage.value = errorMessageAsString(e);
    }
}

async function save() {
    saving.value = true;
    saved.value = false;
    errorMessage.value = null;
    const values = Object.fromEntries(
        Object.entries(selected.value).map(([key, value]) => [key, value === USE_CONFIGURED ? null : value]),
    );
    try {
        const { data, error } = await GalaxyApi().PUT("/api/admin/extensions/{extension_id}/items/{item_id}/settings", {
            params: { path: path.value },
            body: { values },
        });
        if (error) {
            errorMessage.value = errorMessageAsString(error);
        } else {
            setForm(data);
            saved.value = true;
        }
    } catch (e) {
        errorMessage.value = errorMessageAsString(e);
    } finally {
        saving.value = false;
    }
}

onMounted(load);
</script>

<template>
    <div class="admin-extension-settings">
        <GAlert v-if="errorMessage" variant="danger" show>{{ errorMessage }}</GAlert>
        <LoadingSpan v-if="!form && !errorMessage" message="Loading settings" />
        <form v-if="form" @submit.prevent="save">
            <h1 class="h-lg">{{ form.title }}</h1>
            <GAlert v-if="saved" variant="success" show>Settings saved.</GAlert>
            <div v-for="setting in form.settings" :key="setting.key" class="mb-3">
                <label :for="`admin-setting-${setting.key}`" class="font-weight-bold">{{ setting.label }}</label>
                <GSelect
                    :id="`admin-setting-${setting.key}`"
                    v-model="selected[setting.key]"
                    class="w-auto"
                    :options="selectOptions(setting)" />
                <div class="text-muted" :data-description="`configured ${setting.key}`">
                    {{ configuredText(setting) }}
                </div>
                <div v-if="setting.help" class="text-muted">{{ setting.help }}</div>
            </div>
            <GButton color="blue" type="submit" :disabled="saving">Save</GButton>
        </form>
    </div>
</template>
