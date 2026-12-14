<script setup lang="ts">
import { faBell, faBellSlash } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { computed, ref, watch } from "vue";

import { GalaxyApi } from "@/api";
import type { UserNotificationPreferences } from "@/api/notifications";
import { useConfig } from "@/composables/config";
import { prependPath } from "@/utils/redirect";
import { errorMessageAsString } from "@/utils/simple-error";

import GAlert from "@/components/BaseComponents/GAlert.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GCheckbox from "@/components/BaseComponents/GCheckbox.vue";
import GPopover from "@/components/BaseComponents/GPopover.vue";

const props = withDefaults(defineProps<{ modelValue: boolean; kind?: "workflow" | "tool" }>(), { kind: "workflow" });
const emit = defineEmits<{
    (e: "update:modelValue", value: boolean): void;
    (e: "busy", value: boolean): void;
}>();
const { config, isConfigLoaded } = useConfig();
const notificationsEnabled = computed(() => config.value.enable_notification_system);
const enabled = computed(
    () => isConfigLoaded.value && (notificationsEnabled.value || config.value.server_mail_configured),
);
const category = computed(() => (props.kind === "tool" ? "tool_execution_completed" : "workflow_execution_completed"));
const buttonLabel = computed(() => `Run notifications: ${props.modelValue ? "on" : "off"} for this run`);
const trigger = ref<InstanceType<typeof GButton>>();
const settings = ref<UserNotificationPreferences["workflow_execution_completed"]>();
const emailSupported = ref(false);
// The email choice the user made that is not saved yet. It survives a reload of the preferences
// and is saved once that reload finishes, so a click while the popover refreshes is not lost.
const pendingEmail = ref<boolean>();
const loading = ref(false);
const saving = ref(false);
const busy = computed(() => loading.value || saving.value || pendingEmail.value !== undefined);
const errorMessage = ref<string | null>(null);

watch(busy, (value) => emit("busy", value), { flush: "sync" });

async function loadPreferences() {
    // A save in flight returns the current preferences. A reload started now could be answered
    // with data from before the save and land after it, overwriting the saved choice.
    if (!notificationsEnabled.value || loading.value || saving.value) {
        return;
    }
    loading.value = true;
    errorMessage.value = null;
    try {
        const { data, error, response } = await GalaxyApi().GET("/api/notifications/preferences");
        if (error) {
            throw error;
        }
        settings.value = data.preferences[category.value];
        emailSupported.value = response.headers.get("supported-channels")?.split(",").includes("email") ?? false;
    } catch (error) {
        errorMessage.value = errorMessageAsString(error);
        pendingEmail.value = undefined;
    } finally {
        loading.value = false;
    }
    await savePendingEmail();
}

function saveEmailPreference(email: boolean) {
    pendingEmail.value = email;
    if (!loading.value) {
        savePendingEmail();
    }
}

async function savePendingEmail() {
    if (pendingEmail.value === undefined || saving.value) {
        return;
    }
    saving.value = true;
    errorMessage.value = null;
    try {
        // Send another PUT only if the user clicked again while one was in flight. If the server
        // stores a different value than requested, show what it stored instead of retrying.
        let email = pendingEmail.value;
        while (settings.value && email !== undefined && email !== settings.value.channels.email) {
            const { data, error } = await GalaxyApi().PUT("/api/notifications/preferences", {
                body: {
                    preferences: {
                        [category.value]: {
                            ...settings.value,
                            channels: { ...settings.value.channels, email },
                        },
                    },
                },
            });
            if (error) {
                throw error;
            }
            settings.value = data.preferences[category.value];
            if (pendingEmail.value === email) {
                break;
            }
            email = pendingEmail.value;
        }
    } catch (error) {
        errorMessage.value = errorMessageAsString(error);
    } finally {
        pendingEmail.value = undefined;
        saving.value = false;
    }
}

watch(enabled, (value) => {
    if (!value) {
        emit("update:modelValue", false);
    }
});
</script>

<template>
    <span v-if="enabled" class="d-inline-flex align-items-center" data-test-id="completion-notification">
        <GButton
            ref="trigger"
            size="small"
            transparent
            color="blue"
            :title="buttonLabel"
            :aria-label="buttonLabel"
            data-test-id="completion-notification-button">
            <FontAwesomeIcon :icon="props.modelValue ? faBell : faBellSlash" fixed-width />
        </GButton>
        <GPopover
            :target="() => trigger"
            triggers="click blur"
            placement="bottomright"
            title="Run notifications"
            custom-class="completion-notification-popover"
            @shown="loadPreferences">
            <div class="completion-notification-settings">
                <h3 v-if="notificationsEnabled" class="h6">This run</h3>
                <GCheckbox
                    :model-value="props.modelValue"
                    data-test-id="send-notification-checkbox"
                    @update:model-value="emit('update:modelValue', $event)">
                    {{ notificationsEnabled ? "Notify me" : "Email me" }}
                </GCheckbox>
                <p class="text-muted mt-1 mb-0">When this run needs attention or finishes.</p>
                <template v-if="notificationsEnabled">
                    <h3 class="h6 mt-3">Delivery settings</h3>
                    <p v-if="loading && !settings" role="status">Loading delivery settings…</p>
                    <GCheckbox
                        v-if="emailSupported"
                        :model-value="pendingEmail ?? settings?.channels.email ?? false"
                        :disabled="!settings"
                        data-test-id="completion-email-checkbox"
                        @update:model-value="saveEmailPreference($event)">
                        Send email
                    </GCheckbox>
                    <p v-if="emailSupported" class="text-muted mt-1" role="status">
                        {{ pendingEmail === undefined ? "Saved" : "Saving" }} for future and active
                        {{ props.kind }} runs.
                    </p>
                    <p v-else-if="settings" class="text-muted">Email delivery is not available on this server.</p>
                    <GAlert v-if="settings && !settings.enabled" variant="warning">
                        {{ props.kind === "tool" ? "Tool" : "Workflow" }} notifications are off in your account. Enable
                        them in notification settings.
                    </GAlert>
                    <GAlert v-if="errorMessage" variant="warning">
                        Could not load or save settings: {{ errorMessage }}
                        <GButton v-if="!settings" size="small" :disabled="loading" @click="loadPreferences">
                            Retry
                        </GButton>
                    </GAlert>
                    <a
                        :href="prependPath('/user/notifications/preferences')"
                        target="_blank"
                        rel="noopener noreferrer"
                        aria-label="All notification settings (opens in a new tab)">
                        All notification settings
                    </a>
                </template>
            </div>
        </GPopover>
    </span>
</template>

<style scoped>
:global(.completion-notification-popover) {
    max-width: calc(100vw - 1rem);
}

.completion-notification-settings {
    width: 18rem;
    max-width: calc(100vw - 3rem);
}
</style>
