(() => {
    let gtnWebhookLoaded = false;
    let lastUpdate = 0;
    const urlParams = new URLSearchParams(document.location.search);
    const autoLoadTutorial =
        urlParams.get("autoload_gtn_tutorial") === null ? "" : urlParams.get("autoload_gtn_tutorial");

    function removeOverlay() {
        const container = document.getElementById("gtn-container");
        if (container) {
            container.style.visibility = "hidden";
        }
    }

    function showOverlay() {
        // Not there yet if the button is clicked again while the proxy check is still running.
        const container = document.getElementById("gtn-container");
        if (container) {
            container.style.visibility = "visible";
        }
    }

    // Focus would otherwise stay in the hidden iframe, so hand it to the page the button opened.
    function focusMainContent(navigation) {
        Promise.resolve(navigation)
            .catch(() => undefined)
            .then(() => {
                const center = document.getElementById("center");
                const target = center || document.querySelector("#gtn a");
                if (!target) {
                    return;
                }
                if (center && !center.hasAttribute("tabindex")) {
                    // Only for this hand-off: a lasting tabindex would let later clicks on blank areas focus #center.
                    center.setAttribute("tabindex", "-1");
                    center.addEventListener("blur", () => center.removeAttribute("tabindex"), { once: true });
                }
                target.focus({ preventScroll: true });
            });
    }

    function buttonify(el, activate) {
        el.addEventListener("click", activate);
        if (el.tagName.toLowerCase() === "a") {
            return;
        }
        // GTN renders tool and workflow buttons as spans, which are not focusable or keyboard operable on their own.
        if (!el.hasAttribute("role")) {
            el.setAttribute("role", "button");
        }
        if (!el.hasAttribute("tabindex")) {
            el.setAttribute("tabindex", "0");
        }
        el.addEventListener("keydown", (e) => {
            if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                activate();
            }
        });
    }

    function getIframeUrl() {
        let loc;
        try {
            loc = document.getElementById("gtn-embed").contentWindow.location.pathname;
        } catch (e) {
            loc = null;
        }
        return loc;
    }

    function getIframeScroll() {
        let loc;
        try {
            loc = parseInt(document.getElementById("gtn-embed").contentWindow.scrollY);
        } catch (e) {
            loc = 0;
        }
        return loc;
    }

    function persistLocation() {
        // Don't save every scroll event.
        const time = new Date().getTime();
        if (time - lastUpdate < 1000) {
            return;
        }
        lastUpdate = time;
        window.localStorage.setItem("gtn-in-galaxy", `${getIframeScroll()} ${getIframeUrl()}`);
    }

    // Whether this server proxies the GTN at /training-material/. Galaxy serves its client page for
    // unknown paths, so a 200 isn't enough: ask for a JSON file that every GTN build includes.
    function gtnIsProxied() {
        return fetch("/training-material/api/swagger.json").then(
            (response) => {
                const contentType = (response.headers.get("content-type") || "").toLowerCase();
                return response.ok && contentType.includes("json");
            },
            // A failed request also means no usable proxy.
            () => false
        );
    }

    function addIframe() {
        let url;
        let message;
        let onloadscroll;
        gtnWebhookLoaded = true;
        let storedData = false;
        let safe = false;

        // If the GTN is available at /training-material/ we can opt in the fancy
        // click-to-run features. Otherwise we fallback to displaying the real GTN.
        gtnIsProxied()
            .then((proxied) => {
                if (!proxied) {
                    url = `https://training.galaxyproject.org/training-material/${autoLoadTutorial}?utm_source=webhook&utm_medium=noproxy&utm_campaign=gxy`;
                    message = `
                        <span>
                            <a href="https://docs.galaxyproject.org/en/master/admin/special_topics/gtn.html">Click to run</a> unavailable.
                        </span>`;
                } else {
                    safe = true;

                    const storedLocation = window.localStorage.getItem("gtn-in-galaxy");
                    if (
                        storedLocation !== null &&
                        storedLocation.split(" ")[1] !== undefined &&
                        storedLocation.split(" ")[1].startsWith("/training-material/")
                    ) {
                        onloadscroll = storedLocation.split(" ")[0];
                        url = storedLocation.split(" ")[1];
                    } else {
                        url = `/training-material/${autoLoadTutorial}?utm_source=webhook&utm_medium=proxy&utm_campaign=gxy`;
                    }
                    message = "";
                }
            })
            .then(() => {
                document.querySelector("body.full-content").insertAdjacentHTML(
                    "afterbegin",
                    `
                    <div id="gtn-container">
                        <div id="gtn-screen-overlay"></div>
                        <div id="gtn-screen">
                            <div id="gtn-header">
                                <iframe id="gtn-embed" src="${url}" width="80%" height="80%"></iframe>
                                ${message}
                            </div>
                        </div>
                    </div>`
                );

                // Clicking outside of GTN closes it
                document.getElementById("gtn-screen").addEventListener("click", () => {
                    removeOverlay();
                });

                // Only setup the listener if it won't crash things.
                if (safe) {
                    // Listen to the scroll position
                    document.getElementById("gtn-embed").contentWindow.addEventListener("scroll", () => {
                        persistLocation();
                    });
                }

                // Depends on the iframe being present
                document.getElementById("gtn-embed").addEventListener("load", () => {
                    // Save our current location when possible
                    const gtnEmbed = document.getElementById("gtn-embed");
                    if (onloadscroll !== undefined) {
                        document.getElementById("gtn-embed").contentWindow.scrollTo(0, parseInt(onloadscroll));
                        onloadscroll = undefined;
                    }

                    if (safe) {
                        persistLocation();
                    }
                    // Cross-origin pages (the public GTN, or a link followed inside the iframe) can't be modified.
                    if (!gtnEmbed.contentDocument) {
                        return;
                    }
                    // Sites like Zenodo refuse to be framed, so links leaving the GTN open in a new tab.
                    gtnEmbed.contentDocument.addEventListener("click", (e) => {
                        const link = e.target.closest("a[href]");
                        if (!link || link.closest("[data-tool],[data-workflow]")) {
                            return;
                        }
                        let url;
                        try {
                            url = new URL(link.getAttribute("href"), link.baseURI);
                        } catch (err) {
                            return;
                        }
                        if (url.protocol !== "http:" && url.protocol !== "https:") {
                            return;
                        }
                        if (url.origin !== window.location.origin || !url.pathname.startsWith("/training-material/")) {
                            link.setAttribute("target", "_blank");
                            link.relList.add("noopener", "noreferrer");
                        }
                    });
                    // Add the class to the entire GTN page
                    document
                        .getElementById("gtn-embed")
                        .contentDocument.getElementsByTagName("body")[0]
                        .classList.add("galaxy-proxy-active");

                    const gtnToolElements = document
                        .getElementById("gtn-embed")
                        .contentDocument.querySelectorAll("span[data-tool],a[data-tool]");

                    // Buttonify
                    gtnToolElements.forEach(function (el) {
                        buttonify(el, function () {
                            // Tool titles can render as nested markup (e.g. <strong><code>), so read the bound element.
                            const tool_id = el.dataset.tool;

                            if (tool_id === "upload1" || tool_id === "upload") {
                                document.getElementById("tool-panel-upload-button").click();
                                removeOverlay();
                            } else {
                                // vue-router drops a query written into an object's path, so pass a string.
                                const navigation = Galaxy.router.push(`/?tool_id=${encodeURIComponent(tool_id)}`);
                                removeOverlay();
                                focusMainContent(navigation);
                            }
                        });
                    });

                    const gtnWorkflowElements = document
                        .getElementById("gtn-embed")
                        .contentDocument.querySelectorAll("span[data-workflow],a[data-workflow]");

                    // Buttonify
                    gtnWorkflowElements.forEach(function (el) {
                        buttonify(el, () => {
                            // The click target can be nested markup inside the button, so read the bound element.
                            const trs_url = el.dataset.workflow;
                            const navigation = Galaxy.router.push(
                                `/workflows/trs_import?trs_url=${encodeURIComponent(trs_url)}&run_form=true`
                            );
                            removeOverlay();
                            focusMainContent(navigation);
                        });
                    });
                });
            });
    }
    /* The masthead icon may not exist yet when this webhook executes; we need this to wait for that to happen.
     * elementReady function from gist:
     * https://gist.github.com/jwilson8767/db379026efcbd932f64382db4b02853e
     */
    function elementReady(selector) {
        return new Promise((resolve, reject) => {
            let el = document.querySelector(selector);
            if (el) {
                resolve(el);
            }
            new MutationObserver((mutationRecords, observer) => {
                // Query for elements matching the specified selector
                Array.from(document.querySelectorAll(selector)).forEach((element) => {
                    resolve(element);
                    //Once we have resolved we don't need the observer anymore.
                    observer.disconnect();
                });
            }).observe(document.documentElement, {
                childList: true,
                subtree: true,
            });
        });
    }

    elementReady("#gtn a").then((el) => {
        // External stuff may also have attached a click handler here (vue-based masthead)
        // replace with a clean copy of the node to remove all that cruft.
        clean = el.cloneNode(true);
        el.parentNode.replaceChild(clean, el);
        clean.addEventListener("click", (e) => {
            e.preventDefault();
            e.stopPropagation();
            if (!gtnWebhookLoaded) {
                addIframe();
            } else {
                showOverlay();
            }
        });
        if (autoLoadTutorial) {
            clean.click();
        }
    });

    // Remove the overlay on escape button click
    document.addEventListener("keydown", (event) => {
        // Check for escape button - "Escape" (modern browsers), "27" (old browsers)
        if (event.key === "Escape" || event.keyCode === 27) {
            removeOverlay();
        }
    });
})();
