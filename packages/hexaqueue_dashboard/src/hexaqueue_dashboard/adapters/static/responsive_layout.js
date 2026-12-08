(() => {
    if (window.__hqResponsiveLayoutLoaded) {
        return;
    }
    window.__hqResponsiveLayoutLoaded = true;

    const MOBILE_MEDIA_QUERY = "(max-width: 767px)";
    const mql = window.matchMedia(MOBILE_MEDIA_QUERY);
    let scheduled = false;

    const extractElementId = (node) => {
        if (!node || !node.id) {
            return null;
        }
        if (node.id.startsWith("ng-")) {
            return node.id.slice(3);
        }
        if (node.id.startsWith("c")) {
            return node.id.slice(1);
        }
        return null;
    };

    const syncResponsiveElements = () => {
        scheduled = false;
        const isMobile = mql.matches;
        const els =
            typeof mounted_app !== "undefined" && mounted_app
                ? mounted_app.elements
                : null;
        if (!els) {
            window.setTimeout(scheduleSync, 50);
            return;
        }
        document.querySelectorAll(".hq-responsive-table").forEach((node) => {
            const id = extractElementId(node);
            if (id && els[id] && els[id].props && els[id].props.grid !== isMobile) {
                els[id].props.grid = isMobile;
            }
        });
        document.querySelectorAll(".hq-mobile-dialog").forEach((node) => {
            const id = extractElementId(node);
            if (id && els[id] && els[id].props && els[id].props.maximized !== isMobile) {
                els[id].props.maximized = isMobile;
            }
        });
    };

    const scheduleSync = () => {
        if (!scheduled) {
            scheduled = true;
            window.requestAnimationFrame(syncResponsiveElements);
        }
    };

    window.__hqSyncResponsive = syncResponsiveElements;
    mql.addEventListener("change", scheduleSync);

    if (document.body) {
        const observer = new MutationObserver(scheduleSync);
        observer.observe(document.body, { childList: true, subtree: true });
    } else {
        document.addEventListener("DOMContentLoaded", () => {
            const observer = new MutationObserver(scheduleSync);
            observer.observe(document.body, { childList: true, subtree: true });
            scheduleSync();
        });
    }

    syncResponsiveElements();
})();
