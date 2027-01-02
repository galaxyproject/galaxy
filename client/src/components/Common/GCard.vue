<script setup lang="ts">
import type { SizeProp } from "@fortawesome/fontawesome-svg-core";
import { faStar as farStar } from "@fortawesome/free-regular-svg-icons";
import {
    faCaretDown,
    faEdit,
    faPen,
    faSpinner,
    faStar,
    faTimes,
    type IconDefinition,
} from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { useResizeObserver } from "@vueuse/core";
import { BLink } from "bootstrap-vue";
import { computed, onBeforeUnmount, ref, useSlots, watch } from "vue";

import { sizeToGSize, variantToColor } from "@/components/BaseComponents/variantToColor";
import type { BootstrapSize } from "@/components/Common";
import { useMarkdown } from "@/composables/markdown";
import { useCompactViewport } from "@/composables/useCompactViewport";
import { useUid } from "@/composables/utils/uid";
import localize from "@/utils/localization";

import type { CardAction, CardBadge, CardIndicator, Title, TitleIcon, TitleSize } from "./GCard.types";
import { chooseHeaderLayout, type GCardHeaderLayout } from "./gCardHeaderLayout";

import GBadge from "@/components/BaseComponents/GBadge.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GButtonGroup from "@/components/BaseComponents/GButtonGroup.vue";
import GCheckbox from "@/components/BaseComponents/GCheckbox.vue";
import GDropdown from "@/components/BaseComponents/GDropdown.vue";
import GDropdownItem from "@/components/BaseComponents/GDropdownItem.vue";
import GTooltip from "@/components/BaseComponents/GTooltip.vue";
import Heading from "@/components/Common/Heading.vue";
import TextSummary from "@/components/Common/TextSummary.vue";
import StatelessTags from "@/components/TagsMultiselect/StatelessTags.vue";
import UtcDate from "@/components/UtcDate.vue";

/**
 * Narrowest the title gets before the badges move to their own row; matches the title section's flex-basis
 */
const TITLE_MIN_WIDTH_REM = 10;

interface Props {
    /** Unique identifier for the card
     * @default useUid("g-card-").value
     */
    id?: string;

    /** Badges displayed in the top-right corner
     * @default []
     */
    badges?: CardBadge[];

    /** Whether the card is bookmarked
     * @default undefined
     */
    bookmarked?: boolean;

    /** Whether the card is clickable (emits click events)
     * @default undefined
     */
    clickable?: boolean;

    /** Additional CSS classes for the card container
     * @default ""
     */
    containerClass?: string | string[];

    /** Additional CSS classes for the card content
     * @default ""
     */
    contentClass?: string | string[];

    /** Whether the card is marked as current/active
     * @default false
     */
    current?: boolean;

    /** Description text (supports Markdown)
     * @default ""
     */
    description?: string;

    /** Extra actions shown in dropdown menu
     * @default []
     */
    extraActions?: CardAction[];

    /** Whether the truncated description is HTML; it is sanitized before it is rendered
     * @default undefined
     */
    descriptionIsHtml?: boolean;

    /** Whether to show full description (no truncation)
     * @default undefined
     */
    fullDescription?: boolean;

    /** Whether displayed in grid view mode
     * @default false
     */
    gridView?: boolean;

    /** Indicators shown as small buttons/icons
     * @default []
     */
    indicators?: CardIndicator[];

    /** Max visible tags before "show more"
     * @default 3
     */
    maxVisibleTags?: number;

    /** Primary actions in card footer
     * @default []
     */
    primaryActions?: CardAction[];

    /** Whether the card represents published content
     * @default false
     */
    published?: boolean;

    /** Tooltip text for rename button
     * @default "Rename"
     */
    renameTitle?: string;

    /** Whether the card title is editable
     * @default false
     */
    canRenameTitle?: boolean;

    /** Whether the card title can be cleared, showing a clear (x) control
     * beside the rename pencil. Use for optional titles that fall back to a
     * default when unset.
     * @default false
     */
    canClearTitle?: boolean;

    /** Tooltip text for the clear-title button
     * @default "Clear"
     */
    clearTitleTooltip?: string;

    /** Secondary actions in card footer
     * @default []
     */
    secondaryActions?: CardAction[];

    /** Whether the card is selectable via checkbox
     * @default false
     */
    selectable?: boolean;

    /** Whether the card is currently selected
     * @default false
     */
    selected?: boolean;

    /** When true, dims the card when it is not selected
     * @default false
     */
    dimWhenUnselected?: boolean;

    /** Tooltip text and accessible name for the select checkbox; defaults to "Select <title>"
     * @default ""
     */
    selectTitle?: string;

    /** Whether to show bookmark button
     * @default undefined
     */
    showBookmark?: boolean;

    /** Tags displayed in card footer
     * @default []
     */
    tags?: string[];

    /** Whether tags are editable/clickable
     * @default false
     */
    tagsEditable?: boolean;

    /** Card title (string or interactive object)
     * @default ""
     */
    title?: Title;

    /** Badges displayed next to title
     * @default []
     */
    titleBadges?: CardBadge[];

    /** Icon displayed before title
     * @default undefined
     */
    titleIcon?: TitleIcon;

    /** Whether the title should be truncated to a certain number of lines
     * @default undefined
     */
    titleNLines?: number;

    /** Size of the card title
     * @default "sm"
     */
    titleSize?: TitleSize;

    /** Icon for update time badge
     * @default faEdit
     */
    updateTimeIcon?: IconDefinition;

    /** Last update timestamp
     * @default ""
     */
    updateTime?: string;

    /** Tooltip for update time badge
     * @default "Last updated"
     */
    updateTimeTitle?: string;

    /** Whether this card is highlighted (for example, as a range selection anchor)
     * @default false
     */
    highlighted?: boolean;

    /** Whether the card is disabled (non-interactive, dimmed appearance)
     * @default false
     */
    disabled?: boolean;

    /** Tooltip text to show when the card is disabled
     * @default undefined
     */
    disabledTitle?: string;
}

const props = withDefaults(defineProps<Props>(), {
    id: () => useUid("g-card-").value,
    badges: () => [],
    containerClass: "",
    contentClass: "",
    current: false,
    description: "",
    extraActions: () => [],
    gridView: false,
    indicators: () => [],
    maxVisibleTags: 3,
    primaryActions: () => [],
    published: false,
    renameTitle: "Rename",
    canRenameTitle: false,
    canClearTitle: false,
    clearTitleTooltip: "Clear",
    secondaryActions: () => [],
    selectable: false,
    selected: false,
    selectTitle: "",
    tags: () => [],
    tagsEditable: false,
    title: "",
    titleBadges: () => [],
    titleIcon: undefined,
    titleNLines: undefined,
    titleSize: "sm",
    updateTime: "",
    updateTimeIcon: () => faEdit,
    updateTimeTitle: "Last updated",
    highlighted: false,
    disabled: false,
    disabledTitle: undefined,
});

/**
 * Events emitted by the GCard component
 */
const emit = defineEmits<{
    /** Emitted when card is clicked
     * @event click
     */
    (e: "click", event: MouseEvent | KeyboardEvent): void;

    /** Emitted when bookmark button is clicked
     * @event bookmark
     */
    (e: "bookmark"): Promise<void>;

    /** Emitted when dropdown opens/closes
     * @event dropdown
     */
    (e: "dropdown", open: boolean): void;

    /** Emitted when rename button is clicked
     * @event rename
     */
    (e: "rename"): void;

    /** Emitted when the clear-title button is clicked
     * @event clearTitle
     */
    (e: "clearTitle"): void;

    /** Emitted when selection checkbox is toggled
     * @event select
     */
    (e: "select"): void;

    /** Emitted when title is clicked
     * @event titleClick
     */
    (e: "titleClick"): void;

    /** Emitted when tag is clicked
     * @event tagClick
     */
    (e: "tagClick", tag: string): void;

    /** Emitted when tags are updated
     * @event tagsUpdate
     */
    (e: "tagsUpdate", tags: string[]): void;
    (e: "keydown", event: KeyboardEvent): void;
}>();

const bookmarkLoading = ref(false);

// Track open state of the extra-actions dropdown so the card can raise its
// stacking context while open. Without this, the open menu can visually drop
// over the next card row but get pixel-intercepted by that card's primary
// action buttons (see issue surfaced by Selenium test_delete_and_undelete_history).
const extraActionsOpen = ref(false);

function onExtraDropdown(open: boolean) {
    extraActionsOpen.value = open;
    emit("dropdown", open);
}

/**
 * Toggles bookmark status with loading state
 */
async function toggleBookmark() {
    bookmarkLoading.value = true;
    await emit("bookmark");
    bookmarkLoading.value = false;
}

const { renderMarkdown } = useMarkdown({ noMargin: true, openLinksInNewPage: true });

/**
 * Helper functions for generating consistent element IDs
 */
const getElementId = (cardId: string, element: string) => `g-card-${element}-${cardId}`;
const getIndicatorId = (cardId: string, indicatorId: string) => `g-card-indicator-${indicatorId}-${cardId}`;
const getBadgeId = (cardId: string, badgeId: string) => `g-card-badge-${badgeId}-${cardId}`;

/** Activates a handler badge from the keyboard; link badges (`to`/`href`) keep their native Enter. */
function onBadgeKeydown(event: KeyboardEvent, badge: CardBadge) {
    if (!badge.handler) {
        return;
    }
    // Space would otherwise scroll the page, and Enter bubble to the card.
    event.preventDefault();
    event.stopPropagation();
    badge.handler();
}
const getActionId = (cardId: string, actionId: string) => `g-card-action-${actionId}-${cardId}`;

/**
 * FontAwesome's size tokens don't include "md" -- passing it through today just produces an
 * unstyled "fa-md" class, so this keeps that a no-op explicitly instead of lying to the types.
 */
function toIconSize(size: BootstrapSize | undefined): SizeProp | undefined {
    return size && size !== "md" ? size : undefined;
}

/**
 * Number of lines before title truncation (undefined = no truncation)
 */
const allowedTitleLines = computed(() => props.titleNLines);

const titleLink = ref<{ $el: HTMLElement } | null>(null);
const titleLinkElement = computed(() => titleLink.value?.$el ?? null);
const titleClamped = ref(false);

/**
 * Full name shown under the click hint, only when the clamped title hides part of it
 */
const titleTooltipName = computed(() => {
    if (typeof props.title !== "object" || !titleClamped.value) {
        return "";
    }
    return props.title.label === localize(props.title.title) ? "" : props.title.label;
});

function measureTitle() {
    const link = titleLinkElement.value;
    // 1px threshold, as in v-g-tooltip.onoverflow, for subpixel line-clamp heights
    titleClamped.value = !!props.titleNLines && !!link && link.scrollHeight > link.clientHeight + 1;
}

const titleText = computed(() => (typeof props.title === "object" ? props.title.label : localize(props.title)));

/**
 * Accessible name and tooltip of the select checkbox: the select title if given, else one naming this card
 */
const selectLabel = computed(() => {
    if (props.selectTitle) {
        return props.selectTitle;
    }
    return titleText.value ? `${localize("Select")} ${titleText.value}` : localize("Select for bulk actions");
});

const slots = useSlots();
const isClickable = computed(() => Boolean(props.clickable && !props.disabled));
const clickTarget = ref<HTMLButtonElement | null>(null);

/**
 * Names the click target after the card's title, or else after the slot content shown in its place.
 * Called from the template instead of computed, because slots aren't reactive.
 */
function getClickTargetName() {
    if (slots.default) {
        return { "aria-labelledby": `g-card-content-${props.id}` };
    }
    if (slots.title) {
        return { "aria-labelledby": `g-card-${props.id}-header-title` };
    }
    return titleText.value ? { "aria-label": titleText.value } : { "aria-labelledby": `g-card-content-${props.id}` };
}

const hasExtraActions = computed(() => props.extraActions?.some((ea) => ea.visible ?? true) ?? false);

/** Whether the title heading has content; an empty heading would still be announced by screen readers */
const hasTitle = computed(() =>
    Boolean(props.title || props.titleIcon?.icon || props.canRenameTitle || props.canClearTitle),
);

const hasBadges = computed(() => props.badges?.some((b) => b.visible ?? true) ?? false);

const hasIndicators = computed(() => props.indicators?.some((i) => i.visible ?? true) ?? false);

/**
 * Whether the header's first row holds controls taller than a text-size title line
 */
const hasHeaderControls = computed(
    () =>
        props.selectable || props.canRenameTitle || props.canClearTitle || props.showBookmark || hasExtraActions.value,
);

const headerElement = ref<HTMLElement | null>(null);
const selectElement = ref<HTMLElement | null>(null);
const badgesElement = ref<HTMLElement | null>(null);
const badgeListElement = ref<HTMLElement | null>(null);
const indicatorsElement = ref<HTMLElement | null>(null);
const actionsElement = ref<HTMLElement | null>(null);
const headerLayout = ref<GCardHeaderLayout>("inline");
const { isCompact } = useCompactViewport();
let headerFrame: number | undefined;

/**
 * Places the badges beside the title, under the actions, or on their own row, whichever keeps the title 10rem wide.
 * CSS alone cannot move the badges off the first row while the actions, which follow them in the DOM, stay on it.
 * Only widths that do not depend on the applied layout are read, so the result cannot oscillate.
 */
function measureHeader() {
    const header = headerElement.value;
    const badges = badgesElement.value;
    if (!header || !badges) {
        setHeaderLayout("inline");
        return;
    }
    if (header.clientWidth === 0) {
        return;
    }
    if (isCompact.value) {
        // A phone has no room for badges next to the title: the title would get two short lines.
        setHeaderLayout("stacked");
        return;
    }
    const rootFontSize = parseFloat(getComputedStyle(document.documentElement).fontSize) || 16;
    const badgesGap = parseFloat(getComputedStyle(badges).columnGap) || 0;
    const badgeParts = [badgeListElement.value, indicatorsElement.value].filter((el): el is HTMLElement => !!el);
    setHeaderLayout(
        chooseHeaderLayout({
            actions: actionsElement.value?.offsetWidth,
            available: header.clientWidth,
            badges:
                badgeParts.reduce((sum, el) => sum + el.offsetWidth, 0) +
                badgesGap * Math.max(badgeParts.length - 1, 0),
            gap: parseFloat(getComputedStyle(header).columnGap) || 0,
            select: selectElement.value?.offsetWidth,
            titleMin: TITLE_MIN_WIDTH_REM * rootFontSize,
        }),
    );
}

/**
 * Applies the layout in the next frame, so the class change never resizes observed elements inside the observer callback
 */
function setHeaderLayout(layout: GCardHeaderLayout) {
    if (headerFrame !== undefined) {
        cancelAnimationFrame(headerFrame);
    }
    headerFrame = requestAnimationFrame(() => {
        headerFrame = undefined;
        headerLayout.value = layout;
    });
}

useResizeObserver([headerElement, badgeListElement, indicatorsElement, titleLinkElement], () => {
    measureTitle();
    measureHeader();
});

watch(
    [() => (typeof props.title === "object" ? props.title.label : undefined), () => props.titleNLines],
    measureTitle,
    {
        flush: "post",
    },
);

watch([() => props.selectable, () => props.showBookmark, hasExtraActions, badgesElement, isCompact], measureHeader, {
    flush: "post",
});

onBeforeUnmount(() => {
    if (headerFrame !== undefined) {
        cancelAnimationFrame(headerFrame);
    }
});

function onCardClick(event: MouseEvent) {
    // The select checkbox emits select; its clicks must not also click the card.
    if (!isClickable.value || selectElement.value?.contains(event.target as Node)) {
        return;
    }
    emit("click", event);
}

function onKeyDown(event: KeyboardEvent) {
    if (props.disabled) {
        return;
    }
    // Enter and Space on inner controls (select checkbox, buttons, tag input) belong to them, not to the card.
    if (event.target === clickTarget.value && (event.key === "Enter" || event.key === " ")) {
        event.stopPropagation();
        // The browser would also turn the key into a click on the button.
        event.preventDefault();
        emit("click", event);
    } else if (props.clickable) {
        event.stopPropagation();
        emit("keydown", event);
    }
}

/**
 * Hands focus from the card, given by a mouse click or by a list that moves between its cards, to the click target.
 * The browser has already scrolled the card if it had to, so this must not scroll again.
 */
function onCardFocus() {
    clickTarget.value?.focus({ preventScroll: true });
}
</script>

<template>
    <component
        :is="'div'"
        :id="`g-card-${props.id}`"
        class="g-card pt-0 px-1 mb-2"
        :class="[
            { 'g-card-grid-view': gridView },
            { 'g-card-selected': selected },
            { 'g-card-current': current },
            { 'g-card-published': published },
            { 'g-card-clickable': isClickable },
            { 'g-card-disabled': props.disabled },
            { 'g-card-dim': props.dimWhenUnselected && !props.selected },
            { 'g-card-dropdown-open': extraActionsOpen },
            containerClass,
        ]"
        :tabindex="isClickable ? -1 : undefined"
        :title="props.disabled ? props.disabledTitle : undefined"
        @click="onCardClick"
        @focus.self="onCardFocus"
        @keydown="onKeyDown">
        <!-- A button beside the content, not around it, because a button must not contain the card's other controls.
             The mouse passes through it to the content, whose clicks reach the card. -->
        <button
            v-if="isClickable"
            v-bind="getClickTargetName()"
            ref="clickTarget"
            type="button"
            class="g-card-click-target"
            data-item-click-target
            @click.stop="emit('click', $event)"></button>
        <div
            :id="`g-card-content-${props.id}`"
            class="g-card-content d-flex flex-column justify-content-between h-100 p-2"
            :class="[{ 'g-card-highlighted': props.highlighted }, contentClass]">
            <slot>
                <div class="d-flex flex-column flex-gapy-1">
                    <div
                        :id="`g-card-${props.id}-header`"
                        ref="headerElement"
                        class="g-card-header align-items-start flex-gapx-1"
                        :class="[`g-card-header-${headerLayout}`, { 'g-card-header-selectable': selectable }]">
                        <div
                            v-if="selectable"
                            ref="selectElement"
                            class="g-card-header-select g-card-header-line align-items-center d-flex flex-shrink-0">
                            <slot name="select">
                                <GCheckbox
                                    :id="getElementId(props.id, 'select')"
                                    v-g-tooltip.hover
                                    class="g-card-select-checkbox"
                                    :model-value="selected"
                                    :title="selectLabel"
                                    :aria-label="selectLabel"
                                    @update:model-value="emit('select')" />
                            </slot>
                        </div>

                        <div
                            class="g-card-title-section d-flex flex-column justify-content-center"
                            :class="{ 'g-card-header-line': hasHeaderControls }">
                            <div :id="`g-card-${props.id}-header-title`">
                                <slot name="title">
                                    <Heading
                                        v-if="hasTitle || $slots.titleActions"
                                        :id="getElementId(props.id, 'title')"
                                        bold
                                        inline
                                        :size="props.titleSize">
                                        <FontAwesomeIcon
                                            v-if="props.titleIcon?.icon"
                                            class="mr-1"
                                            :class="props.titleIcon.class"
                                            :icon="props.titleIcon.icon"
                                            :title="props.titleIcon.title"
                                            :size="props.titleIcon.size"
                                            fixed-width />
                                        <BLink
                                            v-if="typeof title === 'object'"
                                            :id="getElementId(props.id, 'title-link')"
                                            ref="titleLink"
                                            :class="{ 'g-card-title-truncate': props.titleNLines }"
                                            @click.stop.prevent="title.handler && title.handler()">
                                            {{ title.label }}
                                        </BLink>
                                        <template v-else>
                                            <span
                                                :id="getElementId(props.id, 'title-text')"
                                                v-g-tooltip.onoverflow
                                                :title="localize(title)"
                                                :class="{ 'g-card-title-truncate': props.titleNLines }">
                                                {{ title }}
                                            </span>
                                        </template>

                                        <slot name="titleActions">
                                            <GButton
                                                v-if="props.canRenameTitle"
                                                :id="getElementId(props.id, 'rename')"
                                                v-g-tooltip.hover
                                                class="inline-icon-button g-card-rename"
                                                transparent
                                                icon-only
                                                color="blue"
                                                :title="localize(props.renameTitle)"
                                                @click="emit('rename')">
                                                <FontAwesomeIcon :icon="faPen" fixed-width />
                                            </GButton>
                                            <GButton
                                                v-if="props.canClearTitle"
                                                :id="getElementId(props.id, 'clear-title')"
                                                v-g-tooltip.hover
                                                class="inline-icon-button g-card-clear-title"
                                                transparent
                                                :title="localize(props.clearTitleTooltip)"
                                                @click="emit('clearTitle')">
                                                <FontAwesomeIcon :icon="faTimes" fixed-width />
                                            </GButton>
                                        </slot>
                                    </Heading>

                                    <!-- Outside the heading, so the hidden tooltip text is not part of its name -->
                                    <GTooltip
                                        v-if="typeof title === 'object'"
                                        :id="getElementId(props.id, 'title-tooltip')"
                                        class="g-card-title-tooltip"
                                        :reference="titleLinkElement">
                                        <div class="g-card-title-tooltip-hint">{{ localize(title.title) }}</div>
                                        <!-- Hidden from the link's description, since the link text already reads the name -->
                                        <div
                                            v-if="titleTooltipName"
                                            class="g-card-title-tooltip-name"
                                            aria-hidden="true">
                                            {{ titleTooltipName }}
                                        </div>
                                    </GTooltip>
                                </slot>
                            </div>

                            <div class="align-items-center d-flex flex-gapx-1">
                                <slot name="titleBadges">
                                    <template v-for="badge in props.titleBadges" :key="badge.id">
                                        <GBadge
                                            v-if="badge.visible ?? true"
                                            :id="getBadgeId(props.id, badge.id)"
                                            v-g-tooltip.hover
                                            :pill="badge.type !== 'badge'"
                                            class="mt-1"
                                            :class="{
                                                'cursor-pointer': badge.handler,
                                                [String(badge.class)]: badge.class,
                                            }"
                                            :status-icon="!badge.icon"
                                            :title="localize(badge.title)"
                                            :aria-label="badge.ariaLabel ? localize(badge.ariaLabel) : undefined"
                                            :variant="badge.variant || 'secondary'"
                                            :to="badge.to"
                                            :role="badge.handler ? 'button' : undefined"
                                            :tabindex="badge.handler ? 0 : undefined"
                                            @click.stop="badge.handler && badge.handler()"
                                            @keydown.enter.space="onBadgeKeydown($event, badge)">
                                            <FontAwesomeIcon v-if="badge.icon" :icon="badge.icon" fixed-width />
                                            {{ localize(badge.label) }}
                                            <span v-if="!badge.label && !badge.ariaLabel" class="sr-only">{{
                                                localize(badge.title)
                                            }}</span>
                                        </GBadge>
                                    </template>
                                </slot>
                            </div>
                        </div>

                        <div
                            v-if="hasBadges || hasIndicators || $slots.badges || $slots.indicators"
                            ref="badgesElement"
                            class="g-card-header-badges align-items-center d-flex flex-gapx-1 flex-shrink-0 mw-100"
                            :class="{ 'g-card-header-line': hasHeaderControls }">
                            <div
                                v-if="hasBadges || $slots.badges"
                                :id="getElementId(props.id, 'badges')"
                                ref="badgeListElement"
                                class="align-items-center d-flex flex-gapx-1 flex-wrap">
                                <slot name="badges">
                                    <template v-for="badge in props.badges" :key="badge.id">
                                        <GBadge
                                            v-if="badge.visible ?? true"
                                            :id="getBadgeId(props.id, badge.id)"
                                            v-g-tooltip.hover.top
                                            :pill="badge.type !== 'badge'"
                                            :class="{
                                                'cursor-pointer': badge.handler,
                                                [String(badge.class)]: badge.class,
                                            }"
                                            :status-icon="!badge.icon"
                                            :title="localize(badge.title)"
                                            :aria-label="badge.ariaLabel ? localize(badge.ariaLabel) : undefined"
                                            :variant="badge.variant || 'secondary'"
                                            :to="badge.to"
                                            :href="badge.href"
                                            :role="badge.handler ? 'button' : undefined"
                                            :tabindex="badge.handler ? 0 : undefined"
                                            @click.stop="badge.handler && badge.handler()"
                                            @keydown.enter.space="onBadgeKeydown($event, badge)">
                                            <FontAwesomeIcon
                                                v-if="badge.icon"
                                                :icon="badge.icon"
                                                fixed-width
                                                :spin="badge.spin" />
                                            {{ localize(badge.label) }}
                                            <span v-if="!badge.label && !badge.ariaLabel" class="sr-only">{{
                                                localize(badge.title)
                                            }}</span>
                                        </GBadge>
                                    </template>
                                </slot>
                            </div>

                            <div
                                v-if="hasIndicators || $slots.indicators"
                                :id="getElementId(props.id, 'indicators')"
                                ref="indicatorsElement">
                                <slot name="indicators">
                                    <template v-for="indicator in props.indicators" :key="indicator.id">
                                        <GButton
                                            v-if="(indicator.visible ?? true) && !indicator.disabled"
                                            v-bind="variantToColor(indicator.variant || 'link')"
                                            :id="getIndicatorId(props.id, indicator.id)"
                                            v-g-tooltip.hover
                                            class="inline-icon-button"
                                            :title="localize(indicator.title)"
                                            :size="sizeToGSize(indicator.size || 'sm')"
                                            :to="indicator.to"
                                            :href="indicator.href"
                                            :disabled="indicator.disabled"
                                            :target="indicator.externalLink ? '_blank' : undefined"
                                            @click.stop="indicator.handler && indicator.handler()">
                                            <FontAwesomeIcon v-if="indicator.icon" :icon="indicator.icon" fixed-width />
                                            {{ localize(indicator.label) }}
                                        </GButton>
                                        <FontAwesomeIcon
                                            v-else-if="
                                                (indicator.visible ?? true) && indicator.disabled && indicator.icon
                                            "
                                            :id="getIndicatorId(props.id, indicator.id)"
                                            :key="`${indicator.id}-icon`"
                                            v-g-tooltip.hover
                                            :title="localize(indicator.title)"
                                            :icon="indicator.icon"
                                            :size="toIconSize(indicator.size) || 'sm'"
                                            fixed-width />
                                    </template>
                                </slot>
                            </div>
                        </div>

                        <div
                            v-if="props.showBookmark || hasExtraActions || $slots['extra-actions']"
                            ref="actionsElement"
                            class="g-card-header-actions align-items-center d-flex flex-shrink-0"
                            :class="{ 'g-card-header-line': hasHeaderControls }">
                            <GButtonGroup v-if="props.showBookmark || (hasExtraActions && !$slots['extra-actions'])">
                                <slot v-if="props.showBookmark" name="bookmark">
                                    <GButton
                                        v-if="!bookmarkLoading"
                                        :id="
                                            getElementId(
                                                props.id,
                                                props.bookmarked ? 'bookmark-remove' : 'bookmark-add',
                                            )
                                        "
                                        v-g-tooltip.hover
                                        class="inline-icon-button"
                                        transparent
                                        icon-only
                                        color="blue"
                                        :title="props.bookmarked ? 'Remove bookmark' : 'Add to bookmarks'"
                                        @click="toggleBookmark">
                                        <FontAwesomeIcon :icon="props.bookmarked ? faStar : farStar" fixed-width />
                                    </GButton>
                                    <GButton
                                        v-else
                                        :id="getElementId(props.id, 'bookmark-loading')"
                                        v-g-tooltip.hover
                                        class="inline-icon-button"
                                        transparent
                                        icon-only
                                        color="blue"
                                        :title="localize('Bookmarking...')"
                                        disabled>
                                        <FontAwesomeIcon :icon="faSpinner" spin fixed-width />
                                    </GButton>
                                </slot>

                                <GDropdown
                                    v-if="hasExtraActions && !$slots['extra-actions']"
                                    :id="getElementId(props.id, 'extra-actions')"
                                    v-g-tooltip.hover
                                    right
                                    no-caret
                                    title="More options"
                                    toggle-class="inline-icon-button"
                                    variant="link"
                                    @show="() => onExtraDropdown(true)"
                                    @hide="() => onExtraDropdown(false)">
                                    <template v-slot:button-content>
                                        <FontAwesomeIcon :icon="faCaretDown" fixed-width />
                                    </template>

                                    <template v-for="ea in props.extraActions" :key="ea.id">
                                        <GDropdownItem
                                            v-if="ea.visible ?? true"
                                            :id="getActionId(props.id, ea.id)"
                                            :disabled="ea.disabled"
                                            :variant="ea.variant || 'link'"
                                            :to="ea.to"
                                            :href="ea.href"
                                            :title="ea.title"
                                            :size="ea.size || 'sm'"
                                            :target="ea.externalLink ? '_blank' : undefined"
                                            @click="ea.handler && ea.handler()">
                                            <FontAwesomeIcon v-if="ea.icon" :icon="ea.icon" fixed-width />
                                            {{ localize(ea.label) }}
                                        </GDropdownItem>
                                    </template>
                                </GDropdown>
                            </GButtonGroup>

                            <slot name="extra-actions" />
                        </div>
                    </div>

                    <div :id="getElementId(props.id, 'description')" class="g-card-description">
                        <slot name="description">
                            <template v-if="props.description">
                                <TextSummary
                                    v-if="!props.fullDescription"
                                    :id="getElementId(props.id, 'text-summary')"
                                    :description="props.description"
                                    :is-html="props.descriptionIsHtml" />
                                <div v-else v-sanitize-html:links="renderMarkdown(props.description)" />
                            </template>
                        </slot>
                    </div>
                </div>

                <div
                    :id="getElementId(props.id, 'footer')"
                    class="g-card-footer align-items-end align-items-sm-stretch d-flex flex-sm-column justify-content-between">
                    <slot name="tags">
                        <StatelessTags
                            :id="getElementId(props.id, 'tags')"
                            inline
                            :clickable="props.tagsEditable"
                            :model-value="props.tags"
                            :disabled="!props.tagsEditable"
                            :max-visible-tags="props.maxVisibleTags"
                            @update:model-value="emit('tagsUpdate', $event)"
                            @tag-click="emit('tagClick', $event)" />
                    </slot>

                    <div
                        :id="getElementId(props.id, 'footer-update-time-actions')"
                        class="g-card-footer-row align-items-center d-flex flex-gapy-1 flex-sm-wrap justify-content-between">
                        <slot name="update-time">
                            <div
                                v-if="props.updateTime"
                                :id="`g-card-${props.id}-update-time`"
                                class="align-self-end mt-1">
                                <GBadge
                                    v-g-tooltip.hover
                                    pill
                                    variant="secondary"
                                    :title="localize(props.updateTimeTitle)">
                                    <FontAwesomeIcon :icon="props.updateTimeIcon" fixed-width />

                                    <UtcDate :date="props.updateTime" mode="elapsed" />
                                </GBadge>
                            </div>
                        </slot>

                        <div class="align-items-center d-flex flex-gapx-1 justify-content-end ml-auto">
                            <slot name="secondary-actions">
                                <GButtonGroup
                                    v-if="props.secondaryActions?.length"
                                    :id="getElementId(props.id, 'secondary-actions')"
                                    class="g-card-secondary-actions mt-1">
                                    <template v-for="sa in props.secondaryActions" :key="sa.id">
                                        <GButton
                                            v-if="sa.visible ?? true"
                                            v-bind="variantToColor(sa.variant || 'outline-primary')"
                                            :id="getActionId(props.id, sa.id)"
                                            v-g-tooltip.hover
                                            :disabled="sa.disabled"
                                            :title="localize(sa.title)"
                                            :size="sizeToGSize(sa.size || 'sm')"
                                            :to="sa.to"
                                            :href="sa.href"
                                            :target="sa.externalLink ? '_blank' : undefined"
                                            @click.stop="sa.handler && sa.handler()">
                                            <FontAwesomeIcon
                                                v-if="sa.icon"
                                                :icon="sa.icon"
                                                fixed-width
                                                :size="toIconSize(sa.size)" />
                                            <span class="g-card-secondary-action-label">
                                                {{ localize(sa.label) }}
                                            </span>
                                        </GButton>
                                    </template>
                                </GButtonGroup>
                            </slot>

                            <div :id="getElementId(props.id, 'primary-actions')" class="d-flex flex-gapx-1">
                                <slot name="primary-actions">
                                    <template v-if="props.primaryActions?.length">
                                        <template v-for="pa in props.primaryActions" :key="pa.id">
                                            <GButton
                                                v-if="pa.visible ?? true"
                                                v-bind="variantToColor(pa.variant || 'primary')"
                                                :id="getActionId(props.id, pa.id)"
                                                v-g-tooltip.hover
                                                :disabled="pa.disabled"
                                                :title="localize(pa.title)"
                                                :size="sizeToGSize(pa.size || 'sm')"
                                                :to="pa.to"
                                                :href="pa.href"
                                                :target="pa.externalLink ? '_blank' : undefined"
                                                :class="[
                                                    'mt-1',
                                                    {
                                                        'inline-icon-button': pa.inline,
                                                        [String(pa.class)]: pa.class,
                                                    },
                                                ]"
                                                @click.stop="pa.handler && pa.handler()">
                                                <FontAwesomeIcon
                                                    v-if="pa.icon"
                                                    :icon="pa.icon"
                                                    :size="toIconSize(pa.size)"
                                                    fixed-width />
                                                {{ localize(pa.label) }}
                                            </GButton>
                                        </template>
                                    </template>
                                </slot>
                            </div>
                        </div>
                    </div>
                </div>
            </slot>
        </div>
    </component>
</template>

<style scoped lang="scss">
@import "@/style/scss/theme/blue.scss";
@import "@/style/scss/_breakpoints.scss";

.g-card {
    container: g-card / inline-size;
    width: 100%;

    // While the extra-actions dropdown is open, raise this card above its
    // siblings so the menu does not get pixel-intercepted by a neighboring
    // card's primary action buttons drawn at the same screen coordinates,
    // and relax the content's overflow:hidden so popper-positioned menu
    // items (especially when flipped above the toggle) are not clipped.
    &.g-card-dropdown-open {
        position: relative;
        z-index: 2;

        .g-card-content {
            overflow: visible;
        }
    }

    &.g-card-grid-view {
        width: calc(100% / 3);

        @container cards-list (max-width: #{$breakpoint-xl}) {
            width: calc(100% / 2);
        }

        @container cards-list (max-width: #{$breakpoint-sm}) {
            width: 100%;
        }
    }

    &.g-card-selected .g-card-content {
        background-color: $brand-light;
        border-color: $brand-primary;
    }

    &.g-card-dim .g-card-content {
        filter: saturate(0.5);
        opacity: 0.7;
        transition:
            filter 0.15s ease,
            opacity 0.15s ease;
    }

    &.g-card-dim:hover .g-card-content {
        filter: none;
        opacity: 1;
    }

    &.g-card-current .g-card-content {
        background-color: $brand-light;
        border-width: 2px;
        border-color: $brand-primary;
        border-left: 0.25rem solid $brand-primary;
    }

    &.g-card-published .g-card-content {
        border-left: 0.25rem solid $brand-primary;
    }

    &.g-card-highlighted .g-card-content {
        box-shadow: 0 0 0 0.2rem transparentize($brand-primary, 0.75);
    }

    &.g-card-disabled {
        cursor: default;

        .g-card-content {
            filter: saturate(0.3);
            opacity: 0.5;
        }
    }

    &.g-card-clickable {
        cursor: pointer;
        position: relative;

        &:hover,
        &:focus-within {
            .g-card-content {
                border-color: $brand-secondary;
                box-shadow: 0 0 0 0.5px;
                background-color: lighten($brand-light, 0.5);
            }
        }

        // A current row that's also focused stays on its "current" blue
        // styling instead of swapping to the gray focus ring — keeps the
        // just-clicked row visually selected. Non-current focused rows still
        // get the gray ring for keyboard-navigation accessibility.
        &.g-card-current:focus-within .g-card-content {
            border-color: $brand-primary;
            background-color: $brand-light;
            box-shadow: none;
        }
    }

    .g-card-click-target {
        position: absolute;
        inset: 0;
        padding: 0;
        border: none;
        background: transparent;
        pointer-events: none;

        &:focus {
            box-shadow: none;
            outline: none;
        }

        &:focus + .g-card-content {
            border-color: $brand-primary;
            box-shadow: 0 0 0 0.5px;
            background-color: lighten($brand-light, 0.5);
        }
    }

    .g-card-header-line {
        // One shared first-row height so the checkbox, title, badges and actions center on the same line.
        min-height: 1.5rem;
    }

    .g-card-select-checkbox {
        // A square slot as wide as the first row is tall, so the title keeps its indent next to the small native box.
        min-width: 1.5rem;
    }

    .g-card-title-section {
        flex: 1 1 10rem;
        min-width: 0;
    }

    .g-card-header-badges > * {
        // Keeps the measured badge widths independent of the stacked state.
        flex-shrink: 0;
    }

    .g-card-header {
        display: flex;
    }

    .g-card-header-column {
        // Title on the left; the badges sit directly under the actions in a right-hand column.
        display: grid;
        grid-template-areas:
            "title actions"
            "title badges";
        grid-template-columns: minmax(0, 1fr) auto;
        grid-template-rows: auto 1fr;
        row-gap: 0.25rem;

        &.g-card-header-selectable {
            grid-template-areas:
                "select title actions"
                "select title badges";
            grid-template-columns: auto minmax(0, 1fr) auto;
        }

        .g-card-header-select {
            grid-area: select;
        }

        .g-card-title-section {
            grid-area: title;
        }

        .g-card-header-badges {
            grid-area: badges;
            justify-self: end;
        }

        .g-card-header-actions {
            grid-area: actions;
            justify-self: end;
        }
    }

    .g-card-header-stacked {
        flex-wrap: wrap;
        row-gap: 0.25rem;

        .g-card-title-section {
            // Never pushes the actions off the first row, however narrow the card.
            flex-basis: 0;
        }

        .g-card-header-badges {
            // Own row below the title and actions, right edge in line with the caret.
            order: 1;
            flex-basis: 100%;
            flex-wrap: wrap;
            justify-content: flex-end;

            > * {
                // A row wider than the card wraps instead of overflowing; a capped width still measures as stacked.
                max-width: 100%;
            }
        }
    }

    .g-card-rename {
        align-self: flex-start;
    }

    // Below the sm breakpoint the utility classes put the tags next to the update time and the
    // actions. A card that narrow has no room for that: it stacks them like a wider card does.
    @media (max-width: #{$breakpoint-sm - 0.02px}) {
        .g-card-footer {
            flex-direction: column;
            align-items: stretch !important;
        }

        .g-card-footer-row {
            flex-wrap: wrap;
        }
    }

    .g-card-content {
        background-color: $body-bg;
        border: 1px solid $brand-secondary;
        border-radius: 0.5rem;
        overflow: hidden;

        .g-card-description :deep(img) {
            max-width: 100%;
            height: auto;
        }

        .g-card-title-tooltip {
            // Matches v-g-tooltip, since GTooltip grows to the full name's width
            max-width: 300px;
            overflow-wrap: anywhere;

            .g-card-title-tooltip-name {
                margin-top: var(--spacing-2);
            }
        }

        .g-card-title-truncate {
            display: -webkit-box;
            -webkit-box-orient: vertical;
            -webkit-line-clamp: v-bind(allowedTitleLines);
            line-clamp: v-bind(allowedTitleLines);
            overflow: hidden;
            line-height: 1.2;
            white-space: normal;
            text-overflow: unset;
        }

        .g-card-secondary-action-label {
            @container g-card (max-width: #{$breakpoint-sm}) {
                display: none;
            }
        }

        .g-card-secondary-actions .g-button {
            @container g-card (max-width: #{$breakpoint-sm}) {
                // Icon-only buttons collapse to 1em; match the labelled buttons' height.
                min-height: calc(1.5em + 2 * var(--spacing-1) + 2px);
            }
        }
    }

    &:focus {
        outline: none;
    }
}
</style>
