/** Hash helpers for the in-app Help view (`#help`, `#help/redownload`). */
window.parseAppHash = function (hash) {
    let raw = String(hash || "").replace(/^#/, "").trim();
    const q = raw.indexOf("?");
    if (q !== -1) raw = raw.slice(0, q);
    raw = raw || "inventory";
    const slash = raw.indexOf("/");
    if (slash === -1) {
        return { viewId: raw, topic: null };
    }
    let topic = raw.slice(slash + 1);
    try {
        topic = decodeURIComponent(topic);
    } catch (e) {
        /* keep raw topic */
    }
    return { viewId: raw.slice(0, slash), topic: topic || null };
};

window.scrollHelpTopic = function (topic) {
    if (!topic) return;
    const el = document.getElementById("help-" + topic);
    if (el) el.scrollIntoView({ behavior: "smooth", block: "start" });
};

/** Split '#inventory?q=foo&letter=B' into { view, params } (params is a URLSearchParams). */
window.parseHashQuery = function (hash) {
    const raw = String(hash || "").replace(/^#/, "");
    const q = raw.indexOf("?");
    const head = q === -1 ? raw : raw.slice(0, q);
    return {
        view: head.split("/")[0] || "inventory",
        params: new URLSearchParams(q === -1 ? "" : raw.slice(q + 1)),
    };
};

/** Return the hash to show: unknown views fall back to '#inventory'. */
window.normaliseAppHash = function (hash, isKnownView) {
    const parsed = window.parseAppHash(hash);
    if (isKnownView(parsed.viewId)) return hash || "#" + parsed.viewId;
    return "#inventory";
};

/** Fill help links with this host so self-hosters see their own address. */
window.fillHelpOriginLinks = function () {
    document.querySelectorAll("[data-origin-link]").forEach(function (el) {
        el.textContent = location.origin + "/" + el.getAttribute("data-origin-link");
    });
};
document.addEventListener("DOMContentLoaded", window.fillHelpOriginLinks);
