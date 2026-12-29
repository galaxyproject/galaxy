<template>
    <div>
        <GAlert
            v-if="errorMessage && dismissCountDown > 0"
            class="mt-2"
            data-description="form number alert"
            :show="dismissCountDown"
            variant="info"
            dismissible
            @dismissed="resetAlert"
            @dismiss-count-down="($event) => (dismissCountDown = $event)">
            {{ errorMessage }}
            <GProgress
                aria-label="Time until this message closes"
                class="mt-1"
                height="4px"
                borderless
                variant="primary"
                :max="dismissSecs"
                :show-progress="false"
                :value="dismissCountDown" />
        </GAlert>
        <GAlert
            v-else-if="outOfRangeWarning"
            class="mt-2"
            data-description="form number alert"
            :show="true"
            variant="warning">
            {{ outOfRangeWarning }}
        </GAlert>
        <BRow align-v="center">
            <BCol :sm="isRangeValid ? defaultInputSizeWithSlider : false">
                <!-- regular dot and dot on numpad have different codes -->
                <BFormInput
                    :id="id"
                    v-model="currentValue"
                    class="ui-input"
                    :no-wheel="true"
                    :step="step"
                    :type="fieldType"
                    :placeholder="placeholder"
                    :state="showState ? (!currentValue && currentValue !== 0 ? (optional ? null : false) : true) : null"
                    @input="isEditing = true"
                    @blur="isEditing = false"
                    @change="onInputChange"
                    @keypress="isNumberOrDecimal" />
            </BCol>
            <BCol v-if="isRangeValid" class="pl-0">
                <BFormInput
                    v-model="currentValue"
                    class="ui-input"
                    :aria-label="localize('Slider')"
                    :min="min"
                    :max="max"
                    :step="step"
                    type="range" />
            </BCol>
        </BRow>
    </div>
</template>

<script>
import { BCol, BFormInput, BRow } from "bootstrap-vue";

import localize from "@/utils/localization";
import { isDefined } from "@/utils/validation";

import GAlert from "@/components/BaseComponents/GAlert.vue";
import GProgress from "@/components/BaseComponents/GProgress.vue";

export default {
    components: {
        BCol,
        BFormInput,
        BRow,
        GAlert,
        GProgress,
    },
    props: {
        /** Id of the number input, for the field's `<label for>` */
        id: {
            type: String,
            default: undefined,
        },
        modelValue: {
            required: true,
        },
        type: {
            type: String,
            required: true,
            validator: (prop) => ["integer", "float"].includes(prop.toLowerCase()),
        },
        min: {
            type: [Number, String],
            required: false,
            default: undefined,
            validator: (prop) => typeof prop == "number" || prop === null,
        },
        max: {
            type: [Number, String],
            required: false,
            default: undefined,
            validator: (prop) => typeof prop == "number" || prop === null,
        },
        workflowBuildingMode: {
            type: Boolean,
            default: false,
        },
        placeholder: {
            type: String,
            default: "",
        },
        optional: {
            type: Boolean,
            default: false,
        },
        showState: {
            type: Boolean,
            default: false,
        },
    },
    emits: ["update:modelValue"],
    data() {
        return {
            defaultInputSizeWithSlider: 4,
            dismissSecs: 4,
            dismissCountDown: 0,
            errorMessage: "",
            isEditing: false,
            fractionWarning: "This input doesn't allow fractions!",
            negativeWarning: "This input doesn't allow negative numbers!",
            decimalPlaces: this.type.toLowerCase() === "integer" ? 0 : this.getNumberOfDecimals(this.modelValue),
        };
    },
    computed: {
        currentValue: {
            get() {
                return this.modelValue;
            },
            set(newVal, oldVal) {
                if (newVal !== oldVal) {
                    this.$emit("update:modelValue", newVal);
                }
            },
        },
        fieldType() {
            return this.workflowBuildingMode ? "text" : "number";
        },
        isRangeValid() {
            return typeof this.min == "number" && typeof this.max == "number" && this.max > this.min;
        },
        hasInvertedBounds() {
            return typeof this.min === "number" && typeof this.max === "number" && this.min > this.max;
        },
        outOfRangeWarning() {
            if (this.isEditing) {
                return "";
            }
            return this.getOutOfRangeWarning(this.modelValue);
        },
        isInteger() {
            return this.type.toLowerCase() === "integer";
        },
        isFloat() {
            return !this.isInteger;
        },
        canBeNegative() {
            return !isDefined(this.min) || (typeof this.min == "number" && this.min < 0);
        },
        /**
         * Dynamically sets the step value depending on the
         * current value precision when float number.
         */
        step() {
            if (this.isInteger) {
                return 1;
            }
            const numDecimals = this.decimalPlaces;
            if (numDecimals < 2) {
                return 0.1;
            }
            if (numDecimals < 3) {
                return 0.01;
            }
            return 0.001;
        },
    },
    methods: {
        localize,
        onInputChange(value) {
            this.isEditing = false;
            this.resetAlert();
            if (this.isOutOfRange(value)) {
                this.showOutOfRangeWarning(value);
                this.currentValue = this.isAboveMax(value) ? this.max : this.min;
            }
            if (this.isFloat) {
                this.decimalPlaces = this.getNumberOfDecimals(this.currentValue);
            }
        },
        showAlert(error) {
            if (error) {
                this.errorMessage = error;
                this.dismissCountDown = this.dismissSecs;
            }
        },
        /** To only allow numbers, decimal points, and minus sign at the start */
        isNumberOrDecimal(event) {
            const key = event.key;

            // Allow numbers
            if (key >= "0" && key <= "9") {
                return true;
            }

            // Allow decimal point
            if (key === ".") {
                if (this.isFloat) {
                    return true;
                }
                event.preventDefault();
                this.showAlert(this.fractionWarning);
                return false;
            }

            // Allow minus sign at the beginning (if negative numbers are valid)
            if (key === "-") {
                if (this.canBeNegative) {
                    return true;
                }
                event.preventDefault();
                this.showAlert(this.negativeWarning);
                return false;
            }

            // Prevent all other characters
            event.preventDefault();
            return false;
        },
        parseNumericValue(value) {
            if (typeof value === "number") {
                return Number.isFinite(value) ? value : null;
            }
            if (typeof value === "string") {
                const trimmed = value.trim();
                if (trimmed === "") {
                    return null;
                }
                const numericValue = Number(trimmed);
                return Number.isFinite(numericValue) ? numericValue : null;
            }
            return null;
        },
        isAboveMax(value) {
            const numericValue = this.parseNumericValue(value);
            return numericValue !== null && typeof this.max === "number" && numericValue > this.max;
        },
        isBelowMin(value) {
            const numericValue = this.parseNumericValue(value);
            return numericValue !== null && typeof this.min === "number" && numericValue < this.min;
        },
        isOutOfRange(value) {
            if (this.hasInvertedBounds) {
                return false;
            }
            return this.isAboveMax(value) || this.isBelowMin(value);
        },
        getOutOfRangeWarning(value) {
            if (!this.isOutOfRange(value)) {
                return "";
            }
            const displayValue = typeof value === "string" ? value.trim() : value;
            const rangeDetail = this.isAboveMax(value)
                ? `${displayValue} > ${this.max}`
                : `${displayValue} < ${this.min}`;
            return `${displayValue} is out of range! (${rangeDetail})`;
        },
        showOutOfRangeWarning(value) {
            this.showAlert(this.getOutOfRangeWarning(value));
        },
        resetAlert() {
            this.dismissCountDown = 0;
            this.errorMessage = "";
        },
        /**
         * https://stackoverflow.com/questions/10454518/javascript-how-to-retrieve-the-number-of-decimals-of-a-string-number
         */
        getNumberOfDecimals(value) {
            if (value == null) {
                return 0;
            }
            var match = value.toString().match(/(?:\.(\d+))?(?:[eE]([+-]?\d+))?$/);
            if (!match) {
                return 0;
            }
            return Math.max(
                0,
                // Number of digits right of decimal point.
                (match[1] ? match[1].length : 0) -
                    // Adjust for scientific notation.
                    (match[2] ? +match[2] : 0),
            );
        },
    },
};
</script>
