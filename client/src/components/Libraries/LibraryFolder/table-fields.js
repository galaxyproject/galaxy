import localize from "@/utils/localization";

/** Columns of a library folder's contents. A function, because labels can't be localized before the app has started */
export function libraryFolderFields() {
    return [
        {
            label: "Name",
            key: "name",
            sortable: true,
        },
        {
            label: "Description",
            key: "message",
            sortable: true,
        },
        {
            label: "Type",
            key: "type",
            sortable: true,
        },
        {
            label: "Size",
            key: "raw_size",
            sortable: true,
        },
        {
            label: "Updated",
            key: "update_time",
            sortable: true,
        },
        {
            label: "State",
            key: "state",
            sortable: false,
        },
        {
            label: localize("Access"),
            hideLabel: true,
            key: "is_unrestricted",
            sortable: false,
        },
        {
            label: localize("Actions"),
            hideLabel: true,
            key: "buttons",
            sortable: false,
        },
    ];
}
