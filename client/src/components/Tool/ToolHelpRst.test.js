import { getLocalVue } from "@tests/vitest/helpers";
import { enableAutoUnmount, mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { sanitizeHtml } from "@/directives/sanitizeHtml";

import ToolHelpRst from "./ToolHelpRst.vue";

vi.mock("@/onload/loadConfig", () => ({ getAppRoot: () => "/galaxy/" }));

const localVue = getLocalVue();

const inputHelpText = `
<h1>Tool Help</h1>
<p>Hello World</p>
<h2><b>Heading h2</b></h2>
<span>Text</span>
<h2 class="red">Heading</h2>
<h3>h3 Heading</h3>
<h4>h4 Heading</h4>
<a>empty link</a>`;

const expectedHelpText = `
<h3>Tool Help</h3>
<p>Hello World</p>
<h4><b>Heading h2</b></h4>
<span>Text</span>
<h4 class="red">Heading</h4>
<h5>h3 Heading</h5>
<h6>h4 Heading</h6>
<a target="_blank">empty link</a>`;

describe("ToolHelpRst", () => {
    beforeEach(() => {
        vi.mocked(sanitizeHtml).mockClear();
    });
    afterEach(() => {
        vi.mocked(sanitizeHtml).mockClear();
    });
    enableAutoUnmount(afterEach);

    it("demotes headings and opens links in a new tab", () => {
        const wrapper = mount(ToolHelpRst, {
            props: {
                content: inputHelpText,
            },
            global: localVue,
        });

        const help = wrapper.get(".form-help");
        expect(help.element).toContainHTML(expectedHelpText.trim());
    });

    it("renders the formatted help through v-sanitize-html with the links profile", () => {
        mount(ToolHelpRst, {
            props: { content: '<a href="https://galaxyproject.org">link</a>' },
            global: localVue,
        });
        expect(sanitizeHtml).toHaveBeenCalledWith(
            '<a href="https://galaxyproject.org" target="_blank">link</a>',
            "links",
        );
    });

    it("leaves relative and shed-rewritten image sources alone", () => {
        const shedImage = "shed_tool_static/shed/owner/repo/tool/1.0/b.png";
        const content = `<img src="images/a.png"><img src="${shedImage}">`;
        const wrapper = mount(ToolHelpRst, { propsData: { content }, localVue });
        const srcs = wrapper.findAll("img").map((img) => img.attributes("src"));
        expect(srcs).toEqual(["images/a.png", shedImage]);
    });

    it("points relative image sources at the tool's help images", () => {
        const content = `<img src="images/a.png"><img src="/static/images/c.png">`;
        const propsData = { content, toolId: "help_images_rst", toolVersion: "1.0.0" };
        const wrapper = mount(ToolHelpRst, { propsData, localVue });
        const srcs = wrapper.findAll("img").map((img) => img.attributes("src"));
        expect(srcs).toEqual([
            "/galaxy/api/tools/help_images_rst/help_image?path=images%2Fa.png&tool_version=1.0.0",
            "/static/images/c.png",
        ]);
    });
});
