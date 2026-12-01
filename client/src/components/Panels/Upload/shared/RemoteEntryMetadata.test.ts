import { getLocalVue } from "@tests/vitest/helpers";
import { shallowMount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import type { RemoteEntry } from "@/api/remoteFiles";

import RemoteEntryMetadata from "./RemoteEntryMetadata.vue";

const localVue = getLocalVue();

function mountWithSize(size: number | null) {
    const entry = {
        class: "File",
        name: "a",
        uri: "gxremote://source/a",
        path: "/a",
        size,
        ctime: null,
    } as RemoteEntry;
    return shallowMount(RemoteEntryMetadata as object, { propsData: { entry }, localVue });
}

describe("RemoteEntryMetadata", () => {
    it("shows the size of a file", () => {
        expect(mountWithSize(2048).text()).toBe("2 KB");
    });

    it("shows an empty file as 0 b", () => {
        expect(mountWithSize(0).text()).toBe("0 b");
    });

    it("shows no size when the file source does not report it", () => {
        const wrapper = mountWithSize(null);
        expect(wrapper.find(".metadata-item").exists()).toBe(false);
        expect(wrapper.text()).toBe("");
    });
});
