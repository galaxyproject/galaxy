<script setup lang="ts">
import { computed } from "vue";

import type { components } from "@/api/schema";
import { useMarkdown } from "@/composables/markdown";
import { bytesToString } from "@/utils/utils";

import GLink from "@/components/BaseComponents/GLink.vue";
import UtcDate from "@/components/UtcDate.vue";

type HistoryJanitorContent = components["schemas"]["HistoryJanitorNotificationContent"];

const HISTORIES_LIST_URL = "/histories/list";

const props = defineProps<{
    content: HistoryJanitorContent;
}>();

const emit = defineEmits<{
    (e: "navigate"): void;
}>();

const { renderMarkdown } = useMarkdown({ openLinksInNewPage: false });

const totalSize = computed(() => props.content.histories.reduce((total, history) => total + history.size, 0));
const noticeHtml = computed(() => (props.content.notice_message ? renderMarkdown(props.content.notice_message) : ""));
const isDeleted = computed(() => props.content.kind === "deleted");
const isScheduled = computed(() => props.content.kind === "warning" || props.content.kind === "reminder");

function historyLink(id: string) {
    return isDeleted.value ? HISTORIES_LIST_URL : `/histories/view?id=${id}`;
}
</script>

<template>
    <div class="history-janitor-notification" :data-kind="content.kind">
        <p v-if="content.kind === 'notice'" data-description="janitor summary">
            The following histories have not been updated in over {{ content.stale_days }} days and use
            {{ bytesToString(totalSize, true) }} of storage. Please download anything you want to keep and delete the
            histories you no longer need.
        </p>
        <p v-else-if="isScheduled" data-description="janitor summary">
            The following histories have not been updated in over {{ content.stale_days }} days and will be deleted on
            or after the date shown unless they are updated. To keep a history, open it and click
            <strong>Keep this history</strong>, or run a job in it.
        </p>
        <p v-else data-description="janitor summary">
            The following histories have not been updated in over {{ content.stale_days }} days and were deleted. They
            can be restored from your deleted histories until the date shown, after which they are removed permanently.
        </p>

        <ul class="mb-2" data-description="janitor histories">
            <li v-for="history in content.histories" :key="history.id" data-description="janitor history">
                <GLink :to="historyLink(history.id)" @click="emit('navigate')">{{ history.name }}</GLink>
                <span class="text-muted">
                    &ndash; last updated <UtcDate :date="history.update_time" mode="elapsed" />,
                    {{ bytesToString(history.size, true) }}
                </span>
                <span v-if="history.scheduled_date" data-description="janitor scheduled date">
                    &ndash;
                    <template v-if="isDeleted">purged on or after</template>
                    <template v-else>deleted on or after</template>
                    <UtcDate :date="history.scheduled_date" mode="pretty" />
                </span>
            </li>
        </ul>

        <div
            v-if="noticeHtml"
            v-sanitize-html="noticeHtml"
            class="notification-message"
            data-description="janitor notice" />

        <p v-if="content.help_url" class="mb-0">
            <GLink :href="content.help_url" target="_blank" data-description="janitor help link">
                More information
            </GLink>
        </p>
    </div>
</template>
