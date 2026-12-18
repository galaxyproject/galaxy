import { createTestingPinia } from "@pinia/testing";
import { createTestRouter, getLocalVue, nth } from "@tests/vitest/helpers";
import { setupMockHistoryBreadcrumbs } from "@tests/vitest/mockHistoryBreadcrumbs";
import { mount, type VueWrapper } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { setMockConfig } from "@/composables/__mocks__/config";
import { sanitizeHtml } from "@/directives/sanitizeHtml";

import { getCitations } from "./services";

import CitationItem from "./CitationItem.vue";
import MountTarget from "./CitationsList.vue";
import GAlert from "@/components/BaseComponents/GAlert.vue";
import BreadcrumbHeading from "@/components/Common/BreadcrumbHeading.vue";

const localVue = getLocalVue(true);

vi.mock("@/composables/config");

setMockConfig({
    citation_bibtex:
        "@article{Galaxy2024, title={The Galaxy platform for accessible, reproducible, and collaborative data analyses: 2024 update}, author={{The Galaxy Community}}, journal={Nucleic Acids Research}, year={2024}, doi={10.1093/nar/gkae410}, url={https://doi.org/10.1093/nar/gkae410}}",
    citations_export_message_html: 'Please <a href="https://galaxyproject.org/citing-galaxy">cite Galaxy</a>.',
});

vi.mock("@/components/Citation/services", () => ({
    getCitations: vi.fn(() =>
        Promise.resolve({
            citations: [
                {
                    raw: "@article{Hourahine_2020,\n\tdoi = {10.1063/1.5143190},\n\turl = {https://doi.org/10.1063%2F1.5143190},\n\tyear = 2020,\n\tmonth = {mar},\n\tpublisher = {{AIP} Publishing},\n\tvolume = {152},\n\tnumber = {12},\n\tpages = {124101},\n\tauthor = {B. Hourahine and B. Aradi and V. Blum and F. Bonaf{\\'{e}} and A. Buccheri and C. Camacho and C. Cevallos and M. Y. Deshaye and T. Dumitric{\\u{a}} and A. Dominguez and S. Ehlert and M. Elstner and T. van der Heide and J. Hermann and S. Irle and J. J. Kranz and C. K\u00f6hler and T. Kowalczyk and T. Kuba{\\v{r}} and I. S. Lee and V. Lutsker and R. J. Maurer and S. K. Min and I. Mitchell and C. Negre and T. A. Niehaus and A. M. N. Niklasson and A. J. Page and A. Pecchia and G. Penazzi and M. P. Persson and J. {\\v{R}}ez{\\'{a}}{\\v{c}} and C. G. S{\\'{a}}nchez and M. Sternberg and M. St\u00f6hr and F. Stuckenberg and A. Tkatchenko and V. W.-z. Yu and T. Frauenheim},\n\ttitle = {{DFTB}$\\mathplus$, a software package for efficient approximate density functional theory based atomistic simulations},\n\tjournal = {The Journal of Chemical Physics}\n}",
                    cite: {
                        format: vi.fn(
                            () =>
                                '<div class="csl-bib-body"><div data-csl-entry-id="Hourahine_2020" class="csl-entry">Hourahine, B. (2020). DFTB$\\mathplus$, a software package for efficient approximate density functional theory based atomistic simulations. The Journal of Chemical Physics, 152(12), 124101. https://doi.org/10.1063/1.5143190</div></div>',
                        ),
                    },
                },
            ],
            warnings: [],
        }),
    ),
}));

setupMockHistoryBreadcrumbs();

describe("CitationsList", () => {
    let wrapper: VueWrapper;

    async function mountCitationsList(source: string) {
        const pinia = createTestingPinia({ createSpy: vi.fn });

        const router = createTestRouter();
        router.push("/histories/citations?id=test-id");

        wrapper = mount(MountTarget as object, {
            props: {
                id: "test-id",
                source,
            },
            global: localVue,
            pinia,
            router,
        });

        await flushPromises();
    }

    beforeEach(async () => {
        await mountCitationsList("histories");
    });

    it("renders the config Galaxy citation and any fetched citations", () => {
        const citationItems = wrapper.findAllComponents(CitationItem);

        // It finds the Galaxy citation from the config, and the mocked citation for the history tools.
        expect(citationItems.length).toBe(2);

        expect(nth(citationItems, 0).text()).toContain(
            "The Galaxy platform for accessible, reproducible, and collaborative data analyses: 2024 update",
        );
        expect(nth(citationItems, 1).text()).toContain(
            "DFTB$\\mathplus$, a software package for efficient approximate density functional theory based atomistic simulations",
        );
    });

    it("renders citation html through v-sanitize-html", () => {
        const calls = vi.mocked(sanitizeHtml).mock.calls;
        expect(calls).toContainEqual([expect.stringContaining("csl-entry"), "default"]);
    });

    it("renders the configured export message as written", () => {
        const message = 'Please <a href="https://galaxyproject.org/citing-galaxy">cite Galaxy</a>.';
        expect(vi.mocked(sanitizeHtml).mock.calls.map(([html]) => html)).not.toContain(message);
        expect(wrapper.find(".infomessage div").element.innerHTML).toBe(message);
    });

    it("leads back to the history only from the references of a history", async () => {
        expect(wrapper.findComponent(BreadcrumbHeading).exists()).toBe(true);

        await mountCitationsList("invocations");
        expect(getCitations).toHaveBeenLastCalledWith("invocations", "test-id");
        expect(wrapper.findComponent(BreadcrumbHeading).exists()).toBe(false);
        expect(wrapper.find(".infomessage").exists()).toBe(true);
        expect(wrapper.findAllComponents(CitationItem).length).toBe(2);
    });

    it("shows why the references failed to load, instead of an incomplete list", async () => {
        vi.mocked(getCitations).mockRejectedValueOnce(new Error("Galaxy is down"));
        await mountCitationsList("invocations");

        expect(wrapper.findComponent(GAlert).text()).toContain("Failed to load the references: Galaxy is down");
        expect(wrapper.find(".citation-card").exists()).toBe(false);
    });

    it("says it is updating the references, and only fetches them again once no more are expected", async () => {
        await mountCitationsList("invocations");
        vi.mocked(getCitations).mockClear();
        await wrapper.setProps({ updating: true });
        expect(getCitations).not.toHaveBeenCalled();

        let finishFetch = (_result: Awaited<ReturnType<typeof getCitations>>) => {};
        vi.mocked(getCitations).mockReturnValueOnce(new Promise((resolve) => (finishFetch = resolve)));
        await wrapper.setProps({ updating: false });
        expect(getCitations).toHaveBeenCalledTimes(1);
        expect(wrapper.findComponent(GAlert).text()).toContain("Updating references");
        expect(wrapper.findAllComponents(CitationItem).length).toBe(2);

        finishFetch({ citations: [], warnings: [] });
        await flushPromises();
        expect(wrapper.findComponent(GAlert).exists()).toBe(false);
        expect(wrapper.findAllComponents(CitationItem).length).toBe(1);
    });

    it("keeps the loaded references if fetching them again fails", async () => {
        await mountCitationsList("invocations");
        await wrapper.setProps({ updating: true });
        vi.mocked(getCitations).mockRejectedValueOnce(new Error("Galaxy is down"));
        await wrapper.setProps({ updating: false });
        await flushPromises();
        expect(wrapper.findComponent(GAlert).text()).toContain("Failed to update the references");
        expect(wrapper.findAllComponents(CitationItem).length).toBe(2);

        await wrapper.setProps({ updating: true });
        await wrapper.setProps({ updating: false });
        await flushPromises();
        expect(wrapper.findComponent(GAlert).exists()).toBe(false);
        expect(wrapper.findAllComponents(CitationItem).length).toBe(2);
    });
});
