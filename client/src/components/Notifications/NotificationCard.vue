<script setup lang="ts">
import type { IconDefinition } from "@fortawesome/free-solid-svg-icons";
import {
    faCheck,
    faClock,
    faExternalLinkAlt,
    faHourglassHalf,
    faInbox,
    faRetweet,
    faTrash,
    faWrench,
} from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { BLink } from "bootstrap-vue";
import { formatDistanceToNow, parseISO } from "date-fns";
import { computed } from "vue";
import { useRouter } from "vue-router";

import { isRegisteredUser } from "@/api";
import type { UserNotification } from "@/api/notifications";
import type { CardAction, TitleIcon } from "@/components/Common/GCard.types";
import { toolRequestTitle } from "@/components/Notifications/toolInstallationRequest";
import { useMarkdown } from "@/composables/markdown";
import { getAppRoot } from "@/onload/loadConfig";
import { useNotificationsStore } from "@/stores/notificationsStore";
import { useUserStore } from "@/stores/userStore";
import { absPath } from "@/utils/redirect";
import { capitalizeFirstLetter } from "@/utils/strings";

import GCard from "@/components/Common/GCard.vue";
import ToolInstallationRequestDetails from "@/components/Notifications/ToolInstallationRequestDetails.vue";

const props = defineProps<{
    selected?: boolean;
    selectable?: boolean;
    unreadBorder?: boolean;
    notification: UserNotification;
}>();

const emit = defineEmits(["select"]);

const notificationsStore = useNotificationsStore();
const userStore = useUserStore();
const router = useRouter();

const { renderMarkdown } = useMarkdown({ openLinksInNewPage: false });

/**
 * Categories whose message Galaxy writes itself, linking only to its own pages. Notifications sent
 * before these links became relative hold absolute ones built from `galaxy_infrastructure_url`,
 * which can name another origin (by default http://localhost:8080) than the one the user is
 * signed in on, so their links are followed in-app whatever their origin.
 */
const GALAXY_LINK_CATEGORIES = ["tool_execution_completed", "workflow_execution_completed"];

/** The router location of a Galaxy URL: the router's base is the app root, so a path under it drops the root. */
function routerLocation(url: URL): string {
    const root = getAppRoot().replace(/\/+$/, "");
    const path = root && url.pathname.startsWith(`${root}/`) ? url.pathname.slice(root.length) : url.pathname;
    return path + url.search + url.hash;
}

/**
 * The router location of a link Galaxy wrote to one of its own pages. Older notifications hold
 * absolute links built from `galaxy_infrastructure_url`, whose origin can differ from this one.
 */
function galaxyRoute(href: string): string {
    return routerLocation(new URL(href, window.location.origin));
}

function handleMessageClick(event: MouseEvent) {
    const target = event.target as HTMLElement;
    const anchor = target.closest("a");

    if (anchor) {
        const href = anchor.getAttribute("href");
        if (href) {
            try {
                const url = new URL(href, window.location.origin);
                const galaxyLink =
                    GALAXY_LINK_CATEGORIES.includes(props.notification.category) &&
                    ["http:", "https:"].includes(url.protocol);
                // Internal links (same origin or relative path) stay in the user's session.
                if (url.origin === window.location.origin || galaxyLink) {
                    event.preventDefault();
                    router.push(routerLocation(url));
                }
            } catch {
                // If URL parsing fails, let the browser handle it
            }
        }
    }
}

const title = computed(() => {
    if (props.notification.category === "new_shared_item") {
        return `${sharedItemType.value} shared with you by ${props.notification.content.owner_name}`;
    } else if (props.notification.category === "storage_operation") {
        return props.notification.content.subject;
    } else if (props.notification.category === "tool_installation_request") {
        const currentUser = userStore.currentUser;
        return toolRequestTitle(props.notification.content, isRegisteredUser(currentUser) ? currentUser.email : null);
    } else {
        return props.notification.content.subject;
    }
});

const titleIcon = computed<TitleIcon>(() => {
    const iconMap: Record<string, IconDefinition> = {
        new_shared_item: faRetweet,
        storage_operation: faHourglassHalf,
        tool_installation_request: faWrench,
    };
    return {
        icon: iconMap[props.notification.category] ?? faInbox,
        class: `text-${notificationVariant.value}`,
    };
});

const sharedItemType = computed(() => {
    if (props.notification.category === "new_shared_item" && props.notification.content?.item_type) {
        return capitalizeFirstLetter(props.notification.content.item_type);
    } else {
        return "Item";
    }
});

const notificationVariant = computed(() => {
    switch (props.notification.variant) {
        case "urgent":
            return "danger";
        default:
            return props.notification.variant;
    }
});

const primaryActions = computed(() => {
    const tmp: CardAction[] = [
        {
            id: "expiration-time-button",
            label: "",
            title: props.notification?.expiration_time
                ? `This notification will be automatically deleted ${formatDistanceToNow(
                      parseISO(props.notification.expiration_time),
                      {
                          addSuffix: true,
                      },
                  )}`
                : "This notification will never be automatically deleted",
            icon: faHourglassHalf,
            size: "sm",
            class: "inline-icon-button",
            variant: "link",
            inline: true,
            visible: !!(props.notification.seen_time && props.notification.expiration_time),
        },
        {
            id: "delete-button",
            label: "",
            title: "Delete",
            icon: faTrash,
            size: "sm",
            class: "inline-icon-button",
            variant: "link",
            inline: true,
            handler: () => notificationsStore.updateNotification(props.notification, { deleted: true }),
            visible: !!props.notification.expiration_time,
        },
        {
            id: "mark-as-read-button",
            label: "",
            title: "Mark as read",
            icon: faCheck,
            size: "sm",
            class: "inline-icon-button",
            variant: "link",
            inline: true,
            handler: () => notificationsStore.updateNotification(props.notification, { seen: true }),
            visible: !props.notification.seen_time,
        },
    ];

    return tmp.filter((action) => action.visible);
});

function markNotificationAsSeen() {
    notificationsStore.updateNotification(props.notification, { seen: true });
}
</script>

<template>
    <div v-if="props.notification" :id="`notification-card-${props.notification.id}`">
        <GCard
            :id="props.notification.id"
            :title="title"
            :primary-actions="primaryActions"
            :title-size="'sm'"
            :title-icon="titleIcon"
            :selected="props.selected"
            :selectable="props.selectable"
            :update-time="props.notification.publication_time ?? props.notification.create_time"
            :update-time-icon="faClock"
            :update-time-title="`Sent ${props.notification.publication_time ? 'on' : 'at'}`"
            :content-class="[
                props.unreadBorder && !props.notification.seen_time ? 'border-dark unread-notification' : '',
            ]"
            @select="emit('select', [props.notification])">
            <template v-slot:description>
                <template v-if="props.notification.category === 'new_shared_item'">
                    <span>The user</span>{{ " " }}<b>{{ props.notification.content.owner_name }}</b
                    >{{ " " }}<span>shared </span>
                    <BLink
                        v-g-tooltip.bottom
                        :title="`View ${props.notification.content.item_type} in new tab`"
                        class="text-primary"
                        :href="absPath(props.notification.content.slug)"
                        target="_blank"
                        @click="markNotificationAsSeen()">
                        {{ props.notification.content.item_name }}
                        <FontAwesomeIcon :icon="faExternalLinkAlt" fixed-width size="sm" />
                    </BLink>
                    <em>{{ props.notification.content.item_type }}</em
                    >{{ " " }}<span> with you.</span>
                </template>
                <template v-else-if="props.notification.category === 'tool_installation_request'">
                    <ToolInstallationRequestDetails :content="props.notification.content" />
                </template>
                <template v-else-if="props.notification.category === 'storage_operation'">
                    <p>
                        {{ props.notification.content.message }}
                    </p>
                    <p class="mb-1">
                        <strong>Mode:</strong> {{ props.notification.content.mode }}
                        <span class="mx-2">|</span>
                        <strong>State:</strong> {{ props.notification.content.state }}
                    </p>
                    <p class="mb-1">
                        <strong>Total:</strong> {{ props.notification.content.total_count }}
                        <span class="mx-2">|</span>
                        <strong>Succeeded:</strong> {{ props.notification.content.succeeded_count }}
                        <span class="mx-2">|</span>
                        <strong>Failed:</strong> {{ props.notification.content.failed_count }}
                        <span class="mx-2">|</span>
                        <strong>Skipped:</strong> {{ props.notification.content.skipped_count }}
                    </p>
                    <RouterLink
                        class="text-primary"
                        :to="galaxyRoute(props.notification.content.run_url)"
                        @click="markNotificationAsSeen()">
                        Open storage operation run status
                    </RouterLink>
                </template>
                <template v-else>
                    <span
                        v-sanitize-html="renderMarkdown(props.notification.content.message)"
                        class="notification-message"
                        @click="handleMessageClick" />
                </template>
            </template>
        </GCard>
    </div>
</template>

<style lang="scss">
.notification-message {
    p {
        margin: 0;
    }
}

.preserve-lines {
    white-space: pre-line;
}
</style>
