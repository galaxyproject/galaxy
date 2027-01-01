import localize from "@/utils/localization";

/** Columns of the libraries list. A function, because labels can't be localized before the app has started */
export function librariesFields() {
    return [
        {
            label: "Name",
            key: "name",
            sortable: true,
        },
        {
            label: "Description",
            key: "description",
            sortable: false,
        },
        {
            label: "Synopsis",
            key: "synopsis",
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
