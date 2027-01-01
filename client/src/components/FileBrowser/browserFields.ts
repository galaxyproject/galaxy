import type { TableField } from "@/components/Common/GTable.types";
import localize from "@/utils/localization";

/** Columns of the table that browses remote file sources. A function, because labels can't be localized before the app has started */
export function remoteFileBrowserFields(): TableField[] {
    return [
        {
            key: "select",
            label: "",
            width: "40px",
            align: "center",
        },
        {
            key: "user",
            label: localize("Source"),
            hideLabel: true,
            sortable: false,
            width: "35px",
            align: "center",
        },
        {
            key: "name",
            label: "Name",
            sortable: false,
            align: "center",
        },
        {
            key: "details",
            label: "Details",
            sortable: false,
            align: "left",
        },
    ];
}
