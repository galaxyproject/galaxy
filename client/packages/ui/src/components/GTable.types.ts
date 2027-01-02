import type { SizeProp } from "@fortawesome/fontawesome-svg-core";
import type { IconDefinition } from "@fortawesome/free-solid-svg-icons";

import type { ColorVariant } from "./componentVariants";

/** Bootstrap-style variants and sizes, as the table's actions and badges have always taken them */
export type BootstrapVariant =
    | ColorVariant
    | "link"
    | "outline-primary"
    | "outline-secondary"
    | "outline-success"
    | "outline-danger"
    | "outline-warning"
    | "outline-info"
    | "outline-light"
    | "outline-link"
    | "outline-dark";

export type BootstrapSize = "xs" | "sm" | "md" | "lg" | "xl";

/** Table field sorting order */
export type SortOrder = "asc" | "desc";

/** Table field alignment options */
export type FieldAlignment = "left" | "center" | "right";

/** Shared class value shape used by row/cell class bindings */
export type TableClassValue = string | readonly string[] | Record<string, boolean>;

/** Optional per-item class metadata a row can carry to style itself/its cells */
export interface TableItemClassMeta {
    /** CSS classes applied to the row */
    class?: TableClassValue;
    /** CSS classes applied to individual cells, keyed by field key */
    cellClass?: Record<string, TableClassValue>;
}

/** Table field definition */
export interface TableField {
    /** Unique key for the field (matches data property name) */
    key: string;
    /** Display label for the column header */
    label?: string;
    /** Show the header label to assistive technology only, for a column of icons or buttons that needs no visible heading */
    hideLabel?: boolean;
    /** Whether the column is sortable */
    sortable?: boolean;
    /** Custom CSS classes for the column */
    class?: TableClassValue;
    /**
     * Custom CSS classes for the header cell. A stacked table shows the headers of its sortable
     * columns only; `g-table-stacked-header` keeps another one, for a header that holds a control.
     */
    headerClass?: string;
    /** Custom CSS classes for data cells */
    cellClass?: TableClassValue;
    /** Column alignment */
    align?: FieldAlignment;
    /** Width of the column (CSS value) */
    width?: string;
    /** Whether to hide the column on small screens */
    hideOnSmall?: boolean;
    /** Custom formatter function for cell values */
    formatter?: (value: any, key: string, item: any) => string;
}

/** Sort change event payload */
export interface SortChangeEvent {
    /** The field key being sorted */
    sortBy: string;
    /** Whether sorting in descending order */
    sortDesc: boolean;
}

/** Row click event payload */
export interface RowClickEvent<T> {
    /** The row item data */
    item: T;
    /** The row index */
    index: number;
    /** The original mouse/keyboard event */
    event: MouseEvent | KeyboardEvent;
    /** Toggle row details expansion */
    toggleDetails: () => void;
}

/** Row selection event payload */
export interface RowSelectEvent<T> {
    /** The selected row item */
    item: T;
    /** The row index */
    index: number;
    /** Whether the row is now selected */
    selected: boolean;
}

/** Table action button configuration, for rows of type `T` */
export interface TableAction<T = any> {
    /** Unique identifier for the action */
    id: string;
    /** Actions with different groups are separated by a divider in the row's menu; without groups the menu is one list */
    groupId?: string;
    /** Display label for the action */
    label: string;
    /** Tooltip text, for every row or per row (e.g. why the action is disabled) */
    title: string | ((item: T) => string);
    /** FontAwesome icon */
    icon?: IconDefinition;
    /** Bootstrap variant */
    variant?: BootstrapVariant;
    /** Whether the action is disabled, for every row or per row */
    disabled?: boolean | ((item: T) => boolean);
    /** Whether the action is visible, for every row or per row */
    visible?: boolean | ((item: T) => boolean);
    /** Bootstrap component size */
    size?: BootstrapSize;
    /** Vue Router route to navigate to */
    to?: string;
    /** Hyperlink reference */
    href?: string;
    /** Link target attribute */
    target?: string;
    /** Whether link opens in new tab/window */
    externalLink?: boolean;
    /** Click handler function */
    handler?: (item: T, index: number) => void;
}

/** Empty state configuration */
export interface TableEmptyState {
    /** Message to display when no data */
    message: string;
    /** Optional icon to display */
    icon?: IconDefinition;
    /** Bootstrap variant for styling */
    variant?: BootstrapVariant;
}

/** Row status icon configuration */
export interface RowIcon {
    /** FontAwesome icon (required) */
    icon: IconDefinition;
    /** Additional CSS classes */
    class?: string;
    /** Icon size (FontAwesome SizeProp) */
    size?: SizeProp;
    /** Tooltip text */
    title?: string;
    /** Whether icon should spin (loading state) */
    spin?: boolean;
}
