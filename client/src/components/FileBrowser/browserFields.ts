import type { TableField } from "@/components/Common/GTable.types";

/** Columns of the table that browses remote file sources. */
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
            label: "",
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
