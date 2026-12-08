import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import type { HistoryJanitorNotification as HistoryJanitorNotificationType } from "@/api/notifications";

import HistoryJanitorNotification from "./HistoryJanitorNotification.vue";
import GLink from "@/components/BaseComponents/GLink.vue";

const localVue = getLocalVue(true);

type Content = HistoryJanitorNotificationType["content"];

const HISTORIES: Content["histories"] = [
    {
        id: "hist1",
        name: "First stale history",
        update_time: "2025-01-01T00:00:00",
        size: 2048,
        scheduled_date: "2026-03-01T00:00:00",
    },
    {
        id: "hist2",
        name: "Second stale history",
        update_time: "2025-02-01T00:00:00",
        size: 5 * 1024 * 1024,
        scheduled_date: "2026-03-01T00:00:00",
    },
];

function mountJanitor(content: Partial<Content>) {
    const fullContent: Content = {
        category: "history_janitor",
        kind: "notice",
        stale_days: 90,
        histories: HISTORIES.map((h) => ({ ...h, scheduled_date: null })),
        notice_message: null,
        help_url: null,
        ...content,
    };
    return mount(HistoryJanitorNotification as object, {
        props: { content: fullContent },
        global: localVue,
    });
}

describe("HistoryJanitorNotification", () => {
    it("renders a notice with no scheduled dates", () => {
        const wrapper = mountJanitor({ kind: "notice" });

        expect(wrapper.text()).toContain("have not been updated in over 90 days");
        expect(wrapper.text()).toContain("download anything you want to keep");
        expect(wrapper.text()).toContain("First stale history");
        expect(wrapper.text()).toContain("Second stale history");
        expect(wrapper.find("[data-description='janitor scheduled date']").exists()).toBe(false);
    });

    it.each(["warning", "reminder"] as const)("renders a %s with scheduled dates and history links", (kind) => {
        const wrapper = mountJanitor({
            kind,
            histories: HISTORIES,
        });

        expect(wrapper.text()).toContain("Keep this history");
        expect(wrapper.findAll("[data-description='janitor scheduled date']")).toHaveLength(2);
        expect(wrapper.text()).toContain("deleted on or after");
        const links = wrapper.findAllComponents(GLink).map((link) => link.props("to"));
        expect(links).toEqual(["/histories/view?id=hist1", "/histories/view?id=hist2"]);
    });

    it("renders deleted histories linking to the histories list with the purge date", () => {
        const wrapper = mountJanitor({ kind: "deleted", histories: HISTORIES });

        expect(wrapper.text()).toContain("were deleted");
        expect(wrapper.text()).toContain("purged on or after");
        const links = wrapper.findAllComponents(GLink).map((link) => link.props("to"));
        expect(links).toEqual(["/histories/list", "/histories/list"]);
    });

    it("shows a human readable size for each history", () => {
        const wrapper = mountJanitor({ kind: "notice" });

        expect(wrapper.text()).toContain("5.2 MB");
    });

    it("renders the admin notice message as Markdown", () => {
        const wrapper = mountJanitor({ notice_message: "Please **act** soon" });

        expect(wrapper.find("[data-description='janitor notice']").html()).toContain("<strong>act</strong>");
    });

    it("shows the help link only when set", () => {
        const without = mountJanitor({});
        expect(without.find("[data-description='janitor help link']").exists()).toBe(false);

        const wrapper = mountJanitor({ help_url: "https://example.org/help" });
        const link = wrapper.find("[data-description='janitor help link']");
        expect(link.exists()).toBe(true);
        expect(link.attributes("href")).toBe("https://example.org/help");
    });
});
