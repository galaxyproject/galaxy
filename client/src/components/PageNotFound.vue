<script setup lang="ts">
import { computed } from "vue";
import { useRoute } from "vue-router";

import GAlert from "@/components/BaseComponents/GAlert.vue";

const route = useRoute();

const path = computed(() => route.path);
</script>

<template>
    <div class="container page-not-found" data-description="page not found">
        <GAlert variant="warning" show>
            <h2 class="h-md">Page not found</h2>
            <p>
                Galaxy has no page at <code>{{ path }}</code
                >. The link may be mistyped or come from an older version of Galaxy.
            </p>
            <router-link to="/">Return to the home page</router-link>
        </GAlert>
    </div>
</template>

<style scoped>
.page-not-found {
    margin: 4rem auto;
}
</style>
