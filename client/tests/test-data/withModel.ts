import { type Component, defineComponent, h, ref } from "vue";

/**
 * A harness for `component` that plays the parent's part of v-model: every value it emits
 * comes back as its `modelValue`. List the harness in the stories meta's `excludeStories`.
 */
export function withModel(component: Component, name: string) {
    return defineComponent({
        name,
        inheritAttrs: false,
        setup(_props, { attrs }) {
            const value = ref(attrs.modelValue);
            return () =>
                h(component, {
                    ...attrs,
                    modelValue: value.value,
                    "onUpdate:modelValue": (newValue: unknown) => {
                        value.value = newValue;
                    },
                });
        },
    });
}
