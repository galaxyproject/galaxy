<template>
    <div>
        <span v-if="!skipHead" class="label"
            ><b>{{ name }}</b></span
        >
        <b-alert v-if="!!error" variant="danger" show>Error: {{ error }}</b-alert>
        <pre v-if="miscInfo"><code>{{ miscInfo }}</code></pre>
        <pre v-if="peek"><code v-html="sanitizedPeek" /></pre>
        <div v-if="node && node.elements && node.elements.length" :class="{ 'ml-3': !skipHead }">
            <CollectionNode v-for="child in node.elements" :key="child.id" :node="child" />
        </div>
    </div>
</template>

<script>
import purify from "dompurify";

export default {
    name: "CollectionNode",
    props: {
        node: {
            type: Object,
            default: null,
        },
        skipHead: {
            type: Boolean,
            default: false,
        },
    },
    computed: {
        name() {
            return this.node && (this.node.name || this.node.element_identifier || "n/a");
        },
        miscInfo() {
            return this.node && this.node.object && this.node.object.misc_info;
        },
        peek() {
            return this.node && this.node.object && this.node.object.peek;
        },
        sanitizedPeek() {
            // A peek is an HTML table, so it keeps its markup but not styles, scripts or form controls.
            return purify.sanitize(this.peek, {
                USE_PROFILES: { html: true },
                FORBID_TAGS: ["style", "form", "input", "button", "textarea", "select"],
            });
        },
        url() {
            return this.node && this.node.object && this.node.object.url;
        },
        error() {
            return this.node && this.node.object && this.node.object.status === "error";
        },
    },
};
</script>
