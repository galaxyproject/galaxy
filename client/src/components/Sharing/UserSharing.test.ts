import { getFakeRegisteredUser } from "@tests/test-data";
import { getLocalVue, withPlugins } from "@tests/vitest/helpers";
import { setupMockConfig } from "@tests/vitest/mockConfig";
import { enableAutoUnmount, mount, type VueWrapper } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { createPinia } from "pinia";
import { afterEach, describe, expect, it } from "vitest";
import { nextTick } from "vue";
import Multiselect from "vue-multiselect";

import type { ShareableHistoryWithStatus } from "@/api";
import { clickModalButton } from "@/components/BaseComponents/test-utils";
import { useUserStore } from "@/stores/userStore";

import UserSharing from "./UserSharing.vue";
import GModal from "@/components/BaseComponents/GModal.vue";

const SELECTORS = {
    CANCEL_BUTTON: "button.cancel-sharing-with",
    PERMISSION_OPTION_SELECT: '[data-description="sharing permissions change required how"]',
    SAVE_BUTTON: "button.submit-sharing-with",
    SHARED_EMAIL_TAG: ".remove_sharing_with",
};

const localVue = getLocalVue();

enableAutoUnmount(afterEach);

function makeItem(overrides: Partial<ShareableHistoryWithStatus> = {}): ShareableHistoryWithStatus {
    return {
        id: "history_id",
        title: "My History",
        importable: false,
        published: false,
        users_shared_with: [],
        errors: [],
        extra: {
            can_change: [],
            cannot_change: [],
            can_share: true,
            accessible_count: 0,
        },
        ...overrides,
    };
}

function makeItemRequiringPermissionChanges() {
    return makeItem({
        extra: {
            can_change: [{ id: "dataset_id", name: "A Dataset" }],
            cannot_change: [],
            can_share: false,
            accessible_count: 0,
        },
    });
}

function makeItemSharedWithExistingUser() {
    return makeItem({ users_shared_with: [{ email: "existing@test.com", id: "existing_id" }] });
}

function makeOwner() {
    return getFakeRegisteredUser({ email: "owner@test.com", id: "owner_id" });
}

async function mountUserSharing(
    item: ShareableHistoryWithStatus,
    {
        currentUser = makeOwner(),
        isConfigLoaded = true,
        attachTo,
    }: { currentUser?: ReturnType<typeof makeOwner> | null; isConfigLoaded?: boolean; attachTo?: HTMLElement } = {},
) {
    setupMockConfig({ expose_user_email: false }, isConfigLoaded);
    const pinia = createPinia();
    useUserStore(pinia).currentUser = currentUser;

    const wrapper = mount(UserSharing, {
        props: { item, modelClass: "History" },
        global: withPlugins(localVue, pinia),
        attachTo,
    });
    await flushPromises();

    return wrapper;
}

async function addCandidateEmail(wrapper: VueWrapper, email: string) {
    const multiselect = wrapper.findComponent(Multiselect);
    multiselect.vm.$emit("search-change", email);
    multiselect.vm.$emit("close");
    await nextTick();
}

function sharingFormControls(wrapper: VueWrapper) {
    return {
        emailSelector: wrapper.findComponent(Multiselect).exists(),
        saveButton: wrapper.find(SELECTORS.SAVE_BUTTON).exists(),
        cancelButton: wrapper.find(SELECTORS.CANCEL_BUTTON).exists(),
    };
}

const FORM_HIDDEN = { emailSelector: false, saveButton: false, cancelButton: false };
const FORM_SHOWN = { emailSelector: true, saveButton: true, cancelButton: true };

function sharedEmailTags(wrapper: VueWrapper) {
    return wrapper.findAll(SELECTORS.SHARED_EMAIL_TAG).map((tag) => tag.attributes("data-email"));
}

function removeButton(wrapper: VueWrapper, email: string) {
    return wrapper.get<HTMLButtonElement>(
        `${SELECTORS.SHARED_EMAIL_TAG}[data-email="${email}"] .multiselect__tag-icon`,
    );
}

/** Focuses the remove button of a shared email and presses it, as a keyboard user would. */
async function removeWithKeyboard(wrapper: VueWrapper, email: string) {
    const button = removeButton(wrapper, email);
    button.element.focus();
    await button.trigger("click");
    await flushPromises();
}

describe("UserSharing", () => {
    describe("permissions modal", () => {
        it("stays closed when no permission changes are required", async () => {
            const wrapper = await mountUserSharing(makeItem());

            expect(wrapper.findComponent(GModal).props("show")).toBe(false);
        });

        it("opens and lists the datasets when the item requires permission changes", async () => {
            const wrapper = await mountUserSharing(makeItemRequiringPermissionChanges());

            expect(wrapper.findComponent(GModal).props("show")).toBe(true);
            expect(wrapper.text()).toContain("A Dataset");
        });

        it("emits share with the selected permission option when confirmed", async () => {
            const wrapper = await mountUserSharing(makeItemRequiringPermissionChanges());

            await clickModalButton(wrapper, "Ok");

            expect(wrapper.emitted("share")).toEqual([[[], "make_accessible_to_shared"]]);
            expect(wrapper.findComponent(GModal).props("show")).toBe(false);
        });

        it("emits share with the permission option picked in the select", async () => {
            const wrapper = await mountUserSharing(makeItemRequiringPermissionChanges());
            const select = wrapper.get(SELECTORS.PERMISSION_OPTION_SELECT);

            expect(select.element.tagName).toBe("SELECT");
            expect((select.element as HTMLSelectElement).value).toBe("make_accessible_to_shared");

            await select.setValue("make_public");
            await clickModalButton(wrapper, "Ok");

            expect(wrapper.emitted("share")).toEqual([[[], "make_public"]]);
        });

        it("closes and emits cancel when cancelled", async () => {
            const wrapper = await mountUserSharing(makeItemRequiringPermissionChanges());
            expect(wrapper.findComponent(GModal).props("show")).toBe(true);

            await clickModalButton(wrapper, "Cancel");

            expect(wrapper.findComponent(GModal).props("show")).toBe(false);
            expect(wrapper.emitted("cancel")).toEqual([[]]);
        });
    });

    describe("sharing with users", () => {
        it("shows the sharing form once the current user loads", async () => {
            const wrapper = await mountUserSharing(makeItem(), { currentUser: null });
            expect(sharingFormControls(wrapper)).toEqual(FORM_HIDDEN);

            useUserStore().currentUser = makeOwner();
            await nextTick();

            expect(sharingFormControls(wrapper)).toEqual(FORM_SHOWN);
        });

        it("hides the sharing form until the configuration loads", async () => {
            const wrapper = await mountUserSharing(makeItem(), { isConfigLoaded: false });

            expect(sharingFormControls(wrapper)).toEqual(FORM_HIDDEN);
        });

        it("emits share with the existing and entered emails when Save is clicked", async () => {
            const wrapper = await mountUserSharing(makeItemSharedWithExistingUser());
            await addCandidateEmail(wrapper, "new@test.com");

            await wrapper.find(SELECTORS.SAVE_BUTTON).trigger("click");

            expect(wrapper.emitted("share")).toEqual([[["existing@test.com", "new@test.com"]]]);
        });

        it("renders the remove control of a shared-with email as a named native button", async () => {
            const wrapper = await mountUserSharing(makeItemSharedWithExistingUser());

            const remove = removeButton(wrapper, "existing@test.com");
            expect(remove.element.tagName).toBe("BUTTON");
            expect(remove.attributes("type")).toBe("button");
            expect(remove.attributes("aria-label")).toBe("Remove existing@test.com");

            // A native button turns Enter and Space into a click.
            await remove.trigger("click");

            expect(sharedEmailTags(wrapper)).toEqual([]);
        });

        it("keeps keyboard focus in the control after removing the last shared-with email", async () => {
            const item = makeItem({
                users_shared_with: [
                    { email: "first@test.com", id: "first_id" },
                    { email: "last@test.com", id: "last_id" },
                ],
            });
            const wrapper = await mountUserSharing(item, { attachTo: document.body });

            await removeWithKeyboard(wrapper, "last@test.com");

            expect(sharedEmailTags(wrapper)).toEqual(["first@test.com"]);
            expect(document.activeElement?.getAttribute("aria-label")).toBe("Remove first@test.com");

            await removeWithKeyboard(wrapper, "first@test.com");

            expect(sharedEmailTags(wrapper)).toEqual([]);
            expect(document.activeElement).toBe(wrapper.find("input.multiselect__input").element);
        });

        it("resets candidates to the current shared list and emits cancel when Cancel is clicked", async () => {
            const wrapper = await mountUserSharing(makeItemSharedWithExistingUser());
            await addCandidateEmail(wrapper, "new@test.com");
            expect(sharedEmailTags(wrapper)).toEqual(["existing@test.com", "new@test.com"]);

            await wrapper.find(SELECTORS.CANCEL_BUTTON).trigger("click");

            expect(wrapper.emitted("cancel")).toEqual([[]]);
            expect(sharedEmailTags(wrapper)).toEqual(["existing@test.com"]);
            expect(wrapper.find(SELECTORS.SAVE_BUTTON).attributes("aria-disabled")).toBe("true");
        });
    });
});
