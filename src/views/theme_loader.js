// user-theme-driven v1 (username-based)
(function () {
    const root = document.documentElement;

    function hexToRgb(hex) {
        const s = String(hex || "").replace("#", "").trim();
        if (s.length !== 6) return null;
        const r = parseInt(s.slice(0, 2), 16);
        const g = parseInt(s.slice(2, 4), 16);
        const b = parseInt(s.slice(4, 6), 16);
        if ([r, g, b].some(v => !Number.isFinite(v))) return null;
        return [r, g, b];
    }

    function luminance(hex) {
        const rgb = hexToRgb(hex);
        if (!rgb) return 0;
        return (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) / 255;
    }

    function apply(theme) {
        if (!theme || typeof theme !== "object") return;
        const set = (name, value) => {
            if (typeof value === "string" && value.trim()) {
                root.style.setProperty(name, value.trim());
            }
        };
        set("--bg-0", theme.bg);
        set("--bg-1", theme.bg_alt || theme.bg);
        set("--bg-2", theme.bg_soft || theme.bg_alt || theme.bg);
        set("--bg-3", theme.bg_soft || theme.bg_alt || theme.bg);
        set("--accent", theme.focus);
        set("--accent-2", theme.focus_alt || theme.focus);
        set("--text", theme.text);
        set("--text-dim", theme.text_dim);
        set("--text-mute", theme.text_mute);
        set("--line", theme.line);
        set("--line-strong", theme.line);

        const focusRgb = hexToRgb(theme.focus);
        if (focusRgb) {
            root.style.setProperty(
                "--accent-soft",
                `rgba(${focusRgb[0]}, ${focusRgb[1]}, ${focusRgb[2]}, 0.16)`
            );
        }

        const lum = luminance(theme.bg);
        root.classList.toggle("theme-light", lum > 0.5);
        root.classList.toggle("theme-dim", lum > 0.15 && lum <= 0.5);

        if (theme.bg) {
            root.style.background = theme.bg;
        }
    }

    // 清理历史版本可能残留的本地覆盖
    try {
        localStorage.removeItem("portal_theme_mode");
        localStorage.removeItem("portal_theme_cache");
    } catch (_) {}

    // 兼容旧调用（主题按钮已移除，保留空实现避免其他脚本报错）
    window.portalTheme = {
        currentMode() { return null; },
        switchTo() {},
        toggle() {},
    };

    const token = (function () {
        try { return localStorage.getItem("portal_token") || ""; } catch (_) { return ""; }
    })();

    fetch("/api/theme", {
        cache: "no-store",
        headers: token ? { Authorization: "Bearer " + token } : {},
    })
        .then(r => (r.ok ? r.json() : null))
        .then(data => {
            if (!data || !data.theme) return;
            apply(data.theme);
        })
        .catch(() => {});
})();
