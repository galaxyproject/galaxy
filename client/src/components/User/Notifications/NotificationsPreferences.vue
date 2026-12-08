<script setup lang="ts">
import { faCheckCircle, faExclamationCircle, faSave } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { computed, ref, watch } from "vue";

import { GalaxyApi } from "@/api";
import type { NotificationCategory, NotificationChannel, UserNotificationPreferences } from "@/api/notifications";
import { useConfig } from "@/composables/config";
import { Toast } from "@/composables/toast";
import {
    browserSupportsPushNotifications,
    pushNotificationsEnabled,
    togglePushNotifications,
} from "@/composables/utils/pushNotifications";
import { errorMessageAsString } from "@/utils/simple-error";

import NotificationsCategorySettings from "./NotificationsCategorySettings.vue";
import GAlert from "@/components/BaseComponents/GAlert.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import AsyncButton from "@/components/Common/AsyncButton.vue";
import BreadcrumbHeading from "@/components/Common/BreadcrumbHeading.vue";
import LoadingSpan from "@/components/LoadingSpan.vue";

interface NotificationsPreferencesProps {
    embedded?: boolean;
    headerSize?: string;
}

const props = withDefaults(defineProps<NotificationsPreferencesProps>(), {
    embedded: true,
    headerSize: "h-lg",
});

/**
 * Categories not shown in the preferences page:
 * - tool_installation_request: admin-targeted; users should not be able to opt out.
 * - history_janitor: sent as urgent notices about stale histories; users cannot opt out.
 */
const HIDDEN_CATEGORIES: NotificationCategory[] = ["tool_installation_request", "history_janitor"];

const breadcrumbItems = [{ title: "User Preferences", to: "/user" }, { title: "Notifications Preferences" }];

const { config } = useConfig();

const loading = ref(false);
const errorMessage = ref<string | null>(null);
const pushNotificationsGranted = ref(pushNotificationsEnabled());
const notificationsPreferences = ref<UserNotificationPreferences>({});
const supportedChannels = ref<NotificationChannel[]>([]);

const categories = computed<NotificationCategory[]>(() =>
    (Object.keys(notificationsPreferences.value) as NotificationCategory[]).filter(
        (c) => !HIDDEN_CATEGORIES.includes(c),
    ),
);
const showPreferences = computed(() => {
    return !loading.value && config.value?.enable_notification_system && notificationsPreferences.value;
});

async function getNotificationsPreferences() {
    loading.value = true;
    try {
        const { response, data, error } = await GalaxyApi().GET("/api/notifications/preferences");

        if (error) {
            errorMessage.value = errorMessageAsString(error);
            return;
        }

        const serverSupportedChannels = response.headers.get("supported-channels")?.split(",") ?? [];
        supportedChannels.value = serverSupportedChannels as NotificationChannel[];
        notificationsPreferences.value = data.preferences;
    } finally {
        loading.value = false;
    }
}

async function updateNotificationsPreferences() {
    const { data, error } = await GalaxyApi().PUT("/api/notifications/preferences", {
        body: {
            preferences: notificationsPreferences.value,
        },
    });

    if (error) {
        errorMessage.value = errorMessageAsString(error);
        return;
    }

    notificationsPreferences.value = data.preferences;
    Toast.success("Notifications preferences updated");
}

async function onTogglePushNotifications() {
    pushNotificationsGranted.value = await togglePushNotifications();
}

watch(
    () => config.value?.enable_notification_system,
    () => {
        if (config.value?.enable_notification_system) {
            getNotificationsPreferences();
        }
    },
    { immediate: true },
);

function onCategoryEnabledChange(category: NotificationCategory, value: boolean) {
    notificationsPreferences.value[category]!.enabled = value;
}

function onChannelChange(category: NotificationCategory, channel: NotificationChannel, value: boolean) {
    notificationsPreferences.value[category]!.channels[channel] = value;
}
</script>

<template>
    <section class="notifications-preferences">
        <BreadcrumbHeading v-if="props.embedded" :items="breadcrumbItems" />

        <div v-if="config?.enable_notification_system" v-localize class="notifications-preferences-description">
            You can manage notifications channels and preferences here.
        </div>

        <div v-else v-localize class="notifications-preferences-description">
            You can manage push notifications preferences here.
        </div>

        <GAlert v-if="errorMessage" show dismissible fade variant="warning" @dismissed="errorMessage = null">
            {{ errorMessage }}
        </GAlert>

        <GAlert v-if="loading" class="m-2" show variant="info">
            <LoadingSpan message="Loading notifications preferences" />
        </GAlert>

        <div v-else-if="showPreferences" class="notifications-preferences-body">
            <div v-for="category in categories" :key="category" class="card-container">
                <NotificationsCategorySettings
                    :preferences="notificationsPreferences"
                    :supported-channels="supportedChannels"
                    :category="category"
                    @onCategoryEnabledChange="onCategoryEnabledChange"
                    @onChannelChange="onChannelChange" />
            </div>
        </div>

        <div
            v-if="!loading && browserSupportsPushNotifications() && !pushNotificationsGranted"
            class="card-container push-notifications-notice">
            Allow push and tab notifications. To disable, revoke the site notification privilege in your browser.
            <GButton
                v-g-tooltip.hover
                class="mx-2"
                title="Enable push notifications"
                @click="onTogglePushNotifications">
                Enable push notifications
            </GButton>
        </div>

        <GAlert
            v-else-if="!loading && browserSupportsPushNotifications() && pushNotificationsGranted"
            show
            variant="info"
            class="my-2">
            <FontAwesomeIcon :icon="faCheckCircle" />
            Push notifications are enabled. You can disable them by revoking the site notification privilege in your
            browser.
        </GAlert>

        <GAlert v-else-if="!loading" show variant="warning" class="my-2">
            <FontAwesomeIcon :icon="faExclamationCircle" />
            Push notifications are not supported by this browser. You can still receive in-app notifications.
        </GAlert>

        <div v-if="!loading && config?.enable_notification_system" class="d-flex justify-content-center">
            <AsyncButton :action="updateNotificationsPreferences" :icon="faSave" color="blue" size="medium">
                <span v-localize>Save</span>
            </AsyncButton>
        </div>
    </section>
</template>

<style scoped lang="scss">
.notifications-preferences {
    .notifications-preferences-description {
        margin-bottom: 1rem;
    }

    // At most three columns, fewer when a card would get narrower than 15rem.
    .notifications-preferences-body {
        --columns-gap: 1rem;
        display: grid;
        grid-template-columns: repeat(auto-fill, minmax(max(15rem, calc((100% - 2 * var(--columns-gap)) / 3)), 1fr));
        gap: var(--columns-gap);
        margin-bottom: 1rem;

        .card-container {
            margin: 0;
        }
    }

    .push-notifications-notice {
        margin: 0.5rem auto;
        width: fit-content;
    }
}

.card-container {
    margin: 0.5rem;
}
</style>
