<script setup lang="ts">
import { computed } from "vue";

import GBadge from "@/components/BaseComponents/GBadge.vue";
import ExternalLink from "@/components/ExternalLink.vue";

interface Props {
    doi: string;
}

const props = defineProps<Props>();

const doiLink = computed(() => `https://doi.org/${props.doi}`);
</script>

<template>
    <GBadge v-g-tooltip.hover class="doi-badge" title="DOI link">
        <ExternalLink :href="doiLink">
            {{ props.doi }}
        </ExternalLink>
    </GBadge>
</template>
