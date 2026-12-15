/* Trade review chart for holly-test Full analysis.
   Candles + Capital.com tick volume, 30 minutes either side of the trade.
   Visual style matches the Alpha dashboard charts; this file is original.
   Charting library: TradingView Lightweight Charts v4.2.3 (Apache-2.0), vendored. */
(function (root) {
    "use strict";

    const COLORS = {
        bg: "#000000",
        grid: "#0f1419",
        text: "#8b949e",
        border: "#161b22",
        cross: "#3a4350",
        labelBg: "#21262d",
        up: "#26a69a",
        down: "#ef5350",
        donchian: "#26c6da",
        donchianMid: "rgba(38, 198, 218, 0.55)",
        stop: "#ff1744",
        target: "#00e676",
        timeExit: "#9e9e9e",
        invalidated: "#ffa726",
        mae: "#ff8a80",
        mfe: "#69f0ae",
        bubble: "rgba(74, 144, 217, 0.40)",
        bubbleHot: "rgba(79, 195, 247, 0.70)",
        status: "#f0883e",
        foot: "#6e7681",
        title: "#e6edf3",
        buttonBg: "#161b22",
        buttonBorder: "#30363d",
        buttonText: "#c9d1d9",
        rangeFill: "rgba(140, 120, 200, 0.14)",
        rangeFillAlt: "rgba(38, 198, 218, 0.10)",
        rangeHigh: "#7e57c2",
        rangeLow: "#f0883e",
        rangeMid: "rgba(126, 87, 194, 0.65)",
        rangeSqueeze: "rgba(255, 179, 0, 0.12)",
        rangeConfirm: "rgba(38, 198, 218, 0.16)",
        chipBg: "rgba(0, 0, 0, 0.82)",
        invalidation: "#ffa726",
    };

    const RULES = {
        baxter: { label: "Rule 1", shape: "triangle", col: "#00bcd4" },
        entry2: { label: "Rule 2", shape: "diamond", col: "#ffeb3b" },
        rule3: { label: "Rule 3", shape: "square", col: "#66bb6a" },
        rule4: { label: "Rule 4", shape: "arrow", col: "#ff7043" },
        rule5: { label: "Rule 5", shape: "star", col: "#e040fb" },
    };

    const EXIT_LABEL = {
        target: "take-profit",
        stop: "stop",
        time: "time",
        invalidated: "invalidated",
        other: "closed",
    };

    const LEVEL_STYLE = {
        stop: { color: COLORS.stop, style: "dashed" },
        target: { color: COLORS.target, style: "dashed" },
        donchian_upper: { color: COLORS.donchian, style: "solid" },
        donchian_lower: { color: COLORS.donchian, style: "solid" },
        donchian_midpoint: { color: COLORS.donchianMid, style: "dashed" },
        invalidation: { color: COLORS.invalidation, style: "dashed" },
    };

    let libraryPromise = null;

    function appScriptUrl(path) {
        return path;
    }

    function londonOffsetSeconds(epoch) {
        const ms = Number(epoch) * 1000;
        const d = new Date(ms);
        const parts = new Intl.DateTimeFormat("en-GB", {
            timeZone: "Europe/London",
            year: "numeric",
            month: "2-digit",
            day: "2-digit",
            hour: "2-digit",
            minute: "2-digit",
            second: "2-digit",
            hourCycle: "h23",
        }).formatToParts(d);
        const get = (type) => parts.find((p) => p.type === type).value;
        const asUtc = Date.UTC(
            Number(get("year")),
            Number(get("month")) - 1,
            Number(get("day")),
            Number(get("hour")),
            Number(get("minute")),
            Number(get("second"))
        );
        return Math.round(asUtc / 1000 - epoch);
    }

    function chartTime(epoch) {
        const t = Number(epoch);
        if (!Number.isFinite(t)) {
            return null;
        }
        return t + londonOffsetSeconds(t);
    }

    function clockLabel(epoch) {
        if (epoch == null) {
            return "";
        }
        const d = new Date(Number(epoch) * 1000);
        const parts = new Intl.DateTimeFormat("en-GB", {
            timeZone: "Europe/London",
            day: "2-digit",
            month: "short",
            hour: "2-digit",
            minute: "2-digit",
            hourCycle: "h23",
            timeZoneName: "short",
        }).formatToParts(d);
        const get = (type) => (parts.find((p) => p.type === type) || {}).value || "";
        return `${get("day")} ${get("month")} ${get("hour")}:${get("minute")} ${get("timeZoneName")}`;
    }

    function loadScript(src) {
        return new Promise((resolve, reject) => {
            const existing = document.querySelector(`script[data-holly-chart-src="${src}"]`);
            if (existing && root.LightweightCharts) {
                resolve(root.LightweightCharts);
                return;
            }
            const script = document.createElement("script");
            script.src = src;
            script.async = true;
            script.dataset.hollyChartSrc = src;
            script.onload = () => resolve(root.LightweightCharts);
            script.onerror = () => reject(new Error("Unable to load the chart library."));
            document.head.appendChild(script);
        });
    }

    function ensureLibrary(src) {
        if (root.LightweightCharts) {
            return Promise.resolve(root.LightweightCharts);
        }
        if (!libraryPromise) {
            libraryPromise = loadScript(src).then((lib) => {
                if (!lib) {
                    throw new Error("Chart library failed to initialise.");
                }
                return lib;
            });
        }
        return libraryPromise;
    }

    function rollingRvol(volumes, lookback) {
        const out = volumes.map(() => null);
        let windowSum = 0;
        for (let i = 0; i < volumes.length; i += 1) {
            windowSum += volumes[i];
            if (i >= lookback) {
                windowSum -= volumes[i - lookback];
            }
            if (i >= lookback - 1) {
                const mean = windowSum / lookback;
                out[i] = mean > 0 ? volumes[i] / mean : null;
            }
        }
        return out;
    }

    function fallbackRvol(volumes) {
        const positive = volumes.filter((v) => v > 0);
        const mean = positive.length
            ? positive.reduce((a, b) => a + b, 0) / positive.length
            : 0;
        return volumes.map((v) => (mean > 0 ? v / mean : null));
    }

    function levelStyle(level) {
        if (LEVEL_STYLE[level.id]) {
            return LEVEL_STYLE[level.id];
        }
        if (String(level.id || "").startsWith("donchian")) {
            return { color: COLORS.donchian, style: level.derived ? "dashed" : "solid" };
        }
        if (String(level.label || "").toLowerCase().includes("stop")) {
            return { color: COLORS.stop, style: "dashed" };
        }
        if (String(level.label || "").toLowerCase().includes("target")) {
            return { color: COLORS.target, style: "dashed" };
        }
        return { color: COLORS.text, style: "dashed" };
    }

    function ruleOf(payload) {
        const id = (payload.rule && payload.rule.id) || payload.strategy || "";
        return RULES[id] || { label: (payload.rule && payload.rule.name) || id || "Trade", shape: "arrow", col: "#64b5f6" };
    }

    function exitKind(payload) {
        return payload.exit_kind || "other";
    }

    function drawGlyph(ctx, shape, x, y, r, up) {
        ctx.beginPath();
        if (shape === "triangle") {
            const d = up ? 1 : -1;
            ctx.moveTo(x, y - d * r);
            ctx.lineTo(x + r * 0.95, y + d * r * 0.75);
            ctx.lineTo(x - r * 0.95, y + d * r * 0.75);
        } else if (shape === "diamond") {
            ctx.moveTo(x, y - r);
            ctx.lineTo(x + r * 0.8, y);
            ctx.lineTo(x, y + r);
            ctx.lineTo(x - r * 0.8, y);
        } else if (shape === "square") {
            ctx.rect(x - r * 0.75, y - r * 0.75, r * 1.5, r * 1.5);
        } else if (shape === "arrow") {
            const d = up ? 1 : -1;
            const w = r * 0.4;
            ctx.moveTo(x, y - d * r);
            ctx.lineTo(x + r, y);
            ctx.lineTo(x + w, y);
            ctx.lineTo(x + w, y + d * r);
            ctx.lineTo(x - w, y + d * r);
            ctx.lineTo(x - w, y);
            ctx.lineTo(x - r, y);
        } else if (shape === "star") {
            for (let i = 0; i < 10; i += 1) {
                const a = -Math.PI / 2 + (i * Math.PI) / 5;
                const rr = i % 2 ? r * 0.45 : r * 1.05;
                const px = x + rr * Math.cos(a);
                const py = y + rr * Math.sin(a);
                if (i) ctx.lineTo(px, py);
                else ctx.moveTo(px, py);
            }
        } else {
            ctx.arc(x, y, r, 0, Math.PI * 2);
        }
        ctx.closePath();
    }

    function drawExitMark(ctx, kind, x, y, r) {
        ctx.save();
        if (kind === "target") {
            ctx.beginPath();
            ctx.arc(x, y, r, 0, Math.PI * 2);
            ctx.fillStyle = COLORS.target;
            ctx.fill();
            ctx.lineWidth = 2;
            ctx.strokeStyle = "#000000";
            ctx.stroke();
            ctx.lineWidth = 1;
            ctx.strokeStyle = "#ffffff";
            ctx.stroke();
            ctx.restore();
            return;
        }
        if (kind === "stop") {
            ctx.beginPath();
            ctx.moveTo(x - r, y - r);
            ctx.lineTo(x + r, y + r);
            ctx.moveTo(x + r, y - r);
            ctx.lineTo(x - r, y + r);
            ctx.strokeStyle = "#000000";
            ctx.lineWidth = 4.4;
            ctx.lineCap = "round";
            ctx.stroke();
            ctx.strokeStyle = COLORS.stop;
            ctx.lineWidth = 2.4;
            ctx.stroke();
            ctx.restore();
            return;
        }
        if (kind === "time") {
            ctx.fillStyle = COLORS.timeExit;
            ctx.fillRect(x - r, y - r, r * 2, r * 2);
            ctx.strokeStyle = "#000000";
            ctx.lineWidth = 1.2;
            ctx.strokeRect(x - r, y - r, r * 2, r * 2);
            ctx.restore();
            return;
        }
        if (kind === "invalidated") {
            ctx.beginPath();
            ctx.moveTo(x, y - r * 1.2);
            ctx.lineTo(x + r, y);
            ctx.lineTo(x, y + r * 1.2);
            ctx.lineTo(x - r, y);
            ctx.closePath();
            ctx.fillStyle = COLORS.invalidated;
            ctx.fill();
            ctx.strokeStyle = "#000000";
            ctx.lineWidth = 1.2;
            ctx.stroke();
            ctx.restore();
            return;
        }
        ctx.beginPath();
        ctx.arc(x, y, r, 0, Math.PI * 2);
        ctx.strokeStyle = "#ffffff";
        ctx.lineWidth = 1.5;
        ctx.stroke();
        ctx.restore();
    }

    function fmtPnl(value, currency) {
        const number = Number(value);
        if (!Number.isFinite(number)) {
            return "";
        }
        const abs = Math.abs(number).toLocaleString("en-GB", {
            minimumFractionDigits: 2,
            maximumFractionDigits: 2,
        });
        const sign = number < 0 ? "−" : number > 0 ? "+" : "";
        const code = String(currency || "").toUpperCase();
        const symbol = code === "GBP" ? "£" : code === "USD" ? "$" : code === "EUR" ? "€" : "";
        if (symbol) {
            return `${sign}${symbol}${abs}`;
        }
        return code ? `${sign}${abs} ${code}` : `${sign}${abs}`;
    }

    function chipsOverlap(a, b) {
        return !(a.x + a.w + 2 < b.x || b.x + b.w + 2 < a.x || a.y + a.h + 2 < b.y || b.y + b.h + 2 < a.y);
    }

    function drawWiredCurve(ctx, ax, ay, bx, by, color, width, dashed, liftScale, paneH) {
        if (ax == null || ay == null || bx == null || by == null) {
            return;
        }
        const liftWanted = Math.max(24, Math.abs(bx - ax) * 0.35) * (liftScale || 1);
        const midY = Math.min(ay, by);
        const top = 18;
        const lift = Math.min(liftWanted, Math.max(14, midY - top));
        const cx = (ax + bx) / 2;
        const cy = midY - lift;
        ctx.save();
        ctx.strokeStyle = color;
        ctx.lineWidth = width || 1.4;
        if (dashed !== false) {
            ctx.setLineDash([5, 4]);
        }
        ctx.lineJoin = "round";
        ctx.lineCap = "round";
        ctx.beginPath();
        ctx.moveTo(ax, ay);
        ctx.quadraticCurveTo(cx, cy, bx, by);
        ctx.stroke();
        ctx.restore();
    }

    function fmtPx(value) {
        if (value == null || !Number.isFinite(Number(value))) {
            return "–";
        }
        const n = Number(value);
        const abs = Math.abs(n);
        const digits = abs >= 1000 ? 2 : abs >= 10 ? 3 : 5;
        return n.toFixed(digits).replace(/(\.\d*?)0+$/, "$1").replace(/\.$/, "");
    }

    function shortClock(london) {
        const match = String(london || "").match(/(\d{2}:\d{2})/);
        return match ? match[1] : "";
    }

    function bandName(band) {
        const id = String(band.id || "");
        if (id === "sideways_range") return "Sideways";
        if (id === "squeeze") return "Squeeze";
        if (id === "confirmation") return "Confirm";
        if (id === "donchian") return "Donchian";
        const label = String(band.label || id || "Range");
        return label.replace(/\s*\(.*$/, "") || "Range";
    }

    function drawLabelChip(ctx, text, x, y, color, paneW, paneH, prefer, occupied, fontSpec) {
        const label = String(text || "");
        if (!label) {
            return null;
        }
        ctx.save();
        const opts = (fontSpec && typeof fontSpec === "object") ? fontSpec : { font: fontSpec };
        const font = opts.font || "10px Segoe UI, Roboto, Arial, sans-serif";
        ctx.font = font;
        const padX = 5;
        const h = font.indexOf("11px") >= 0 || font.indexOf("bold") >= 0 ? 17 : 15;
        const w = Math.ceil(ctx.measureText(label).width) + padX * 2;
        const side = prefer || "right";
        const margin = 6;
        let bx;
        if (side === "left") {
            bx = x - 8 - w;
        } else if (side === "center") {
            bx = x - w / 2;
        } else {
            bx = x + 8;
        }
        if (bx < margin) {
            bx = margin;
        }
        if (bx + w > paneW - margin) {
            bx = Math.max(margin, paneW - margin - w);
        }
        let by = (side === "below") ? y + 8 : y - h - 6;
        if (by < margin) {
            by = y + 8;
        }
        if (by + h > paneH - margin) {
            by = Math.max(margin, paneH - margin - h);
        }
        const taken = occupied || [];
        const start = by;
        const nudgeLimit = opts.maxNudge != null ? opts.maxNudge : 16;
        for (let step = 0; step < nudgeLimit; step += 1) {
            const trial = { x: bx, y: by, w, h };
            if (!taken.some((other) => chipsOverlap(trial, other))) {
                break;
            }
            const dir = (step % 2 === 0) ? 1 : -1;
            const dist = Math.ceil((step + 1) / 2) * (h + 3);
            by = start + dir * dist;
            if (by < margin) {
                by = margin;
            }
            if (by + h > paneH - margin) {
                by = Math.max(margin, paneH - margin - h);
            }
        }
        ctx.fillStyle = COLORS.chipBg;
        ctx.strokeStyle = color;
        ctx.lineWidth = 1.15;
        ctx.beginPath();
        if (ctx.roundRect) {
            ctx.roundRect(bx, by, w, h, 3);
        } else {
            ctx.rect(bx, by, w, h);
        }
        ctx.fill();
        ctx.stroke();
        ctx.fillStyle = color;
        ctx.textAlign = "left";
        ctx.textBaseline = "middle";
        ctx.fillText(label, bx + padX, by + h / 2 + 0.5);
        ctx.restore();
        const rect = { x: bx, y: by, w, h };
        taken.push(rect);
        return rect;
    }

    function confirmationBand(payload) {
        return ((payload.range || {}).bands || []).find((band) => band.id === "confirmation") || null;
    }

    function candleAt(payload, epoch) {
        const bars = payload.candles || [];
        if (!bars.length || epoch == null) {
            return null;
        }
        const t = Number(epoch);
        let best = bars[0];
        let bestDelta = Math.abs(Number(bars[0].epoch) - t);
        for (let i = 1; i < bars.length; i += 1) {
            const delta = Math.abs(Number(bars[i].epoch) - t);
            if (delta < bestDelta) {
                best = bars[i];
                bestDelta = delta;
            }
        }
        return best;
    }

    function bandStyle(band) {
        const id = String(band.id || "");
        if (id === "squeeze") {
            return { fill: COLORS.rangeSqueeze, high: COLORS.rangeLow, low: COLORS.rangeLow, mid: COLORS.rangeMid };
        }
        if (id === "confirmation") {
            return { fill: COLORS.rangeConfirm, high: COLORS.donchian, low: COLORS.donchian, mid: COLORS.donchianMid };
        }
        if (id === "donchian") {
            return { fill: COLORS.rangeFillAlt, high: COLORS.donchian, low: COLORS.donchian, mid: COLORS.donchianMid };
        }
        return { fill: COLORS.rangeFill, high: COLORS.rangeHigh, low: COLORS.rangeLow, mid: COLORS.rangeMid };
    }

    function buildChrome(container, payload) {
        container.replaceChildren();
        container.classList.add("review-chart");

        const toolbar = document.createElement("div");
        toolbar.className = "review-chart-toolbar";
        const title = document.createElement("div");
        title.className = "review-chart-title";
        const rule = ruleOf(payload);
        const dir = String(payload.direction || "").toUpperCase();
        title.textContent = `${payload.symbol || ""} ${dir} · ${rule.label}`.trim();
        const actions = document.createElement("div");
        actions.className = "review-chart-actions";
        const expand = document.createElement("button");
        expand.type = "button";
        expand.className = "review-chart-expand";
        expand.textContent = "Expand";
        expand.title = "Open a larger chart window";
        const reset = document.createElement("button");
        reset.type = "button";
        reset.className = "review-chart-reset";
        reset.textContent = "Reset";
        reset.title = "Reset zoom and pan";
        const download = document.createElement("button");
        download.type = "button";
        download.className = "review-chart-download";
        download.setAttribute("aria-label", "Download chart PNG");
        download.title = "Download chart PNG";
        download.innerHTML = '<svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true" focusable="false"><path d="M8 2.2v7.2" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"></path><path d="M5.1 7.2 8 10.2 10.9 7.2" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"></path><path d="M3 12.4h10" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"></path></svg>';
        const copyImage = document.createElement("button");
        copyImage.type = "button";
        copyImage.className = "review-chart-copy-image";
        copyImage.setAttribute("aria-label", "Copy chart image");
        copyImage.title = "Copy chart image only";
        copyImage.innerHTML = '<svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true" focusable="false"><rect x="2.2" y="3.2" width="11.6" height="9.6" rx="1.4" fill="none" stroke="currentColor" stroke-width="1.3"></rect><path d="M3.6 11.4 6.4 8.2 8.3 10.1 10.2 7.6 13.2 11.4" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linejoin="round"></path><circle cx="6.1" cy="6.1" r="1" fill="currentColor"></circle></svg>';
        actions.appendChild(expand);
        actions.appendChild(copyImage);
        actions.appendChild(download);
        actions.appendChild(reset);
        toolbar.appendChild(title);
        toolbar.appendChild(actions);

        const preview = document.createElement("div");
        preview.className = "review-chart-preview";
        preview.title = "Click to enlarge";
        const stage = document.createElement("div");
        stage.className = "review-chart-stage";
        const host = document.createElement("div");
        host.className = "review-chart-host";
        const overlay = document.createElement("canvas");
        overlay.className = "review-chart-overlay";
        stage.appendChild(host);
        stage.appendChild(overlay);
        preview.appendChild(stage);

        const status = document.createElement("div");
        status.className = "review-chart-status";
        const coverage = payload.coverage || {};
        if (coverage.missing_bars) {
            status.textContent = `Data gap: ${coverage.missing_bars} missing 1-minute bar${coverage.missing_bars === 1 ? "" : "s"} in the window.`;
        }

        const foot = document.createElement("div");
        foot.className = "review-chart-foot";
        const legend = document.createElement("span");
        legend.className = "review-chart-legend";
        const bits = ["candles + tick volume (Capital.com)"];
        const bands = ((payload.range || {}).bands || []);
        if (bands.length) {
            bits.push(bands.map((b) => b.label).join(", "));
        }
        if (payload.excursions && payload.excursions.mae != null) {
            bits.push(`MAE ${fmtPx(payload.excursions.mae)}${payload.excursions.mae_atr != null ? ` (${payload.excursions.mae_atr} ATR)` : ""}`);
        }
        if (payload.excursions && payload.excursions.mfe != null) {
            bits.push(`MFE ${fmtPx(payload.excursions.mfe)}${payload.excursions.mfe_atr != null ? ` (${payload.excursions.mfe_atr} ATR)` : ""}`);
        }
        legend.textContent = bits.join(" · ");
        const attr = document.createElement("a");
        attr.href = "https://www.tradingview.com";
        attr.target = "_blank";
        attr.rel = "noopener noreferrer";
        attr.textContent = "Charting by TradingView";
        foot.appendChild(legend);
        foot.appendChild(attr);

        container.appendChild(toolbar);
        container.appendChild(preview);
        if (status.textContent) {
            container.appendChild(status);
        }
        container.appendChild(foot);
        return { host, overlay, reset, expand, download, copyImage, stage, preview, title: title.textContent };
    }

    function collectPrices(payload, candles) {
        const prices = [];
        candles.forEach((bar) => {
            if (bar.h != null) prices.push(Number(bar.h));
            if (bar.l != null) prices.push(Number(bar.l));
        });
        (payload.levels || []).forEach((level) => {
            if (level.price != null) prices.push(Number(level.price));
        });
        ((payload.range || {}).bands || []).forEach((band) => {
            if (band.high != null) prices.push(Number(band.high));
            if (band.low != null) prices.push(Number(band.low));
            if (band.mid != null) prices.push(Number(band.mid));
        });
        [payload.entry, payload.exit, (payload.excursions || {}).mae_price, (payload.excursions || {}).mfe_price]
            .forEach((value) => {
                if (value != null) prices.push(Number(value));
            });
        return prices.filter((value) => Number.isFinite(value));
    }

    function modalStageSize() {
        const vw = Math.max(Number(window.innerWidth) || 1280, 900);
        const vh = Math.max(Number(window.innerHeight) || 800, 600);
        const modalW = Math.round(vw * 0.88);
        const modalH = Math.round(vh * 0.86);
        const head = 42;
        return {
            width: Math.max(1100, modalW),
            height: Math.max(620, modalH - head),
        };
    }

    function snapshotFilename(title) {
        const base = String(title || "trade-chart").replace(/[^\w]+/g, "-").replace(/-+/g, "-").replace(/^-|-$/g, "");
        return `${base || "trade-chart"}.png`;
    }

    function waitFrames(count) {
        return new Promise((resolve) => {
            const step = (left) => {
                if (left <= 0) {
                    resolve();
                    return;
                }
                requestAnimationFrame(() => step(left - 1));
            };
            step(Math.max(1, count || 1));
        });
    }

    function renderChart(LWC, container, payload) {

        const candles = payload.candles || [];
        if (!candles.length) {
            container.classList.add("review-chart");
            container.textContent = "No candle data is available for this trade window.";
            return { destroy() {}, open() {}, close() {} };
        }
        const chrome = buildChrome(container, payload);
        const rule = ruleOf(payload);
        const long = String(payload.direction || "").toUpperCase() !== "SHORT";
        const times = candles.map((bar) => chartTime(bar.epoch));
        const ohlc = candles.map((bar, i) => ({
            time: times[i],
            open: bar.o,
            high: bar.h,
            low: bar.l,
            close: bar.c,
        }));
        const volumes = candles.map((bar) => Number(bar.v) || 0);
        let rvols = rollingRvol(volumes, 20);
        if (rvols.every((v) => v == null)) {
            rvols = fallbackRvol(volumes);
        }

        const chart = LWC.createChart(chrome.host, {
            layout: {
                background: { type: "solid", color: COLORS.bg },
                textColor: COLORS.text,
                fontSize: 11,
                attributionLogo: false,
            },
            grid: {
                vertLines: { color: COLORS.grid },
                horzLines: { color: COLORS.grid },
            },
            crosshair: {
                mode: LWC.CrosshairMode.Normal,
                vertLine: { color: COLORS.cross, labelBackgroundColor: COLORS.labelBg },
                horzLine: { color: COLORS.cross, labelBackgroundColor: COLORS.labelBg },
            },
            rightPriceScale: {
                borderColor: COLORS.border,
                scaleMargins: { top: 0.12, bottom: 0.1 },
            },
            timeScale: {
                borderColor: COLORS.border,
                timeVisible: true,
                secondsVisible: false,
                rightOffset: 8,
                fixLeftEdge: true,
                fixRightEdge: true,
            },
            handleScroll: {
                mouseWheel: true,
                pressedMouseMove: true,
                horzTouchDrag: true,
                vertTouchDrag: true,
            },
            handleScale: {
                axisPressedMouseMove: true,
                mouseWheel: true,
                pinch: true,
            },
            autoSize: false,
        });

        const series = chart.addCandlestickSeries({
            upColor: COLORS.up,
            downColor: COLORS.down,
            borderUpColor: COLORS.up,
            borderDownColor: COLORS.down,
            wickUpColor: COLORS.up,
            wickDownColor: COLORS.down,
            priceLineVisible: false,
            lastValueVisible: false,
        });
        series.setData(ohlc);

        const finitePrices = collectPrices(payload, candles);
        if (finitePrices.length) {
            const minP = Math.min(...finitePrices);
            const maxP = Math.max(...finitePrices);
            const pad = Math.max((maxP - minP) * 0.08, Math.abs(maxP) * 0.0002, 0.5);
            series.applyOptions({
                autoscaleInfoProvider: () => ({
                    priceRange: { minValue: minP - pad, maxValue: maxP + pad },
                }),
            });
        }

        const dashed = LWC.LineStyle.Dashed;
        const solid = LWC.LineStyle.Solid;
        (payload.levels || []).forEach((level) => {
            if (level.price == null) {
                return;
            }
            const style = levelStyle(level);
            series.createPriceLine({
                price: Number(level.price),
                color: style.color,
                lineWidth: 1,
                lineStyle: style.style === "solid" ? solid : dashed,
                axisLabelVisible: true,
                title: level.label,
            });
        });

        const fitWindow = () => {
            const first = times[0];
            const last = times[times.length - 1];
            if (first != null && last != null) {
                chart.timeScale().setVisibleRange({ from: first, to: last });
            } else {
                chart.timeScale().fitContent();
            }
        };
        fitWindow();

        const overlay = chrome.overlay;
        const ctx = overlay.getContext("2d");
        const maxVol = Math.max(...volumes, 1);
        let modal = null;
        let backdrop = null;
        let expanded = false;

        function scheduleDraw() {
            requestAnimationFrame(() => {
                drawOverlay();
                requestAnimationFrame(drawOverlay);
            });
        }

        function isPhoneChart() {
            return window.matchMedia && window.matchMedia("(max-width: 960px)").matches;
        }

        function layoutExpandedModal() {
            if (!expanded || !modal || isPhoneChart()) {
                return;
            }
            const panel = document.querySelector(".console-panel");
            const margin = 24;
            const pr = panel ? panel.getBoundingClientRect() : null;
            const left = margin;
            const top = pr ? pr.top : margin;
            const height = pr ? pr.height : Math.max(120, window.innerHeight - top - margin);
            const width = Math.max(160, (pr ? pr.left : window.innerWidth * 0.55) - left);
            modal.style.left = `${left}px`;
            modal.style.top = `${top}px`;
            modal.style.width = `${width}px`;
            modal.style.height = `${Math.max(120, height)}px`;
            modal.style.right = "auto";
            modal.style.bottom = "auto";
            modal.style.transform = "none";
            if (backdrop) {
                backdrop.style.inset = "auto";
                backdrop.style.left = "0";
                backdrop.style.top = "0";
                backdrop.style.bottom = "0";
                backdrop.style.width = `${left + width}px`;
            }
        }

        function resize() {
            if (expanded) {
                layoutExpandedModal();
            }
            const width = chrome.stage.clientWidth || container.clientWidth || 320;
            const height = chrome.stage.clientHeight || (expanded ? 520 : 200);
            chart.applyOptions({ width, height });
            const dpr = window.devicePixelRatio || 1;
            overlay.width = Math.max(1, Math.round(width * dpr));
            overlay.height = Math.max(1, Math.round(height * dpr));
            overlay.style.width = `${width}px`;
            overlay.style.height = `${height}px`;
            ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
            scheduleDraw();
        }

        function coord(epoch, price) {
            if (epoch == null || price == null) {
                return null;
            }
            let x = chart.timeScale().timeToCoordinate(chartTime(epoch));
            if (x == null) {
                const near = candleAt(payload, epoch);
                if (near && near.epoch != null) {
                    x = chart.timeScale().timeToCoordinate(chartTime(near.epoch));
                }
            }
            const y = series.priceToCoordinate(Number(price));
            if (x == null || y == null) {
                return null;
            }
            return { x, y };
        }

        function entryGlyphPos(pricePos, markR, paneH) {
            if (!pricePos) {
                return null;
            }
            const bar = candleAt(payload, payload.entry_time);
            let gy = pricePos.y;
            if (bar) {
                const extreme = long ? bar.l : bar.h;
                const base = extreme != null ? series.priceToCoordinate(Number(extreme)) : null;
                if (base != null) {
                    const off = markR * 2.3;
                    gy = long ? base + 8 + off : base - 8 - off;
                }
            }
            const lo = markR + 18;
            const hi = paneH - markR - 18;
            gy = Math.max(lo, Math.min(hi, gy));
            if (Math.abs(gy - pricePos.y) < markR + 7) {
                gy = pricePos.y + (long ? markR * 2.8 : -markR * 2.8);
                gy = Math.max(lo, Math.min(hi, gy));
            }
            return { x: pricePos.x, y: gy, priceX: pricePos.x, priceY: pricePos.y };
        }

        function clampX(x, paneW) {
            return Math.max(2, Math.min(paneW - 2, x));
        }

        function drawRangeBands(paneW, paneH, occupied, showLabels) {
            const bands = ((payload.range || {}).bands || []).slice();
            const order = { sideways_range: 0, donchian: 1, squeeze: 2, confirmation: 3 };
            bands.sort((a, b) => (order[a.id] ?? 5) - (order[b.id] ?? 5));
            bands.forEach((band) => {
                const style = bandStyle(band);
                const yHigh = band.high != null ? series.priceToCoordinate(Number(band.high)) : null;
                const yLow = band.low != null ? series.priceToCoordinate(Number(band.low)) : null;
                if (yHigh == null && yLow == null) {
                    return;
                }
                const start = coord(band.from_epoch || payload.window && payload.window.from, band.high != null ? band.high : band.low);
                const stop = coord(band.to_epoch || payload.window && payload.window.to, band.low != null ? band.low : band.high);
                let x0 = start ? start.x : 8;
                let x1 = stop ? stop.x : paneW - 8;
                if (x1 < x0) {
                    const tmp = x0; x0 = x1; x1 = tmp;
                }
                x0 = clampX(x0, paneW);
                x1 = clampX(x1, paneW);
                const top = yHigh != null ? yHigh : Math.max(8, (yLow || paneH) - 24);
                const bot = yLow != null ? yLow : Math.min(paneH - 8, (yHigh || 0) + 24);
                const y0 = Math.min(top, bot);
                const y1 = Math.max(top, bot);
                ctx.save();
                ctx.fillStyle = style.fill;
                ctx.fillRect(x0, y0, Math.max(2, x1 - x0), Math.max(2, y1 - y0));
                ctx.setLineDash([5, 4]);
                ctx.lineWidth = 1.2;
                if (yHigh != null) {
                    ctx.strokeStyle = style.high;
                    ctx.beginPath();
                    ctx.moveTo(x0, yHigh);
                    ctx.lineTo(x1, yHigh);
                    ctx.stroke();
                }
                if (yLow != null) {
                    ctx.strokeStyle = style.low;
                    ctx.beginPath();
                    ctx.moveTo(x0, yLow);
                    ctx.lineTo(x1, yLow);
                    ctx.stroke();
                }
                if (band.mid != null) {
                    const yMid = series.priceToCoordinate(Number(band.mid));
                    if (yMid != null) {
                        ctx.strokeStyle = style.mid;
                        ctx.setLineDash([3, 4]);
                        ctx.beginPath();
                        ctx.moveTo(x0, yMid);
                        ctx.lineTo(x1, yMid);
                        ctx.stroke();
                    }
                }
                ctx.restore();
                if (showLabels === false) {
                    return;
                }
                const midX = (x0 + x1) / 2;
                const name = bandName(band);
                const derived = band.derived || band.mid_derived ? " (derived)" : "";
                if (band.high != null && yHigh != null) {
                    drawLabelChip(ctx, `${name} high ${fmtPx(band.high)}${band.derived ? " (derived)" : ""}`, midX, yHigh, style.high, paneW, paneH, "center", occupied);
                }
                if (band.low != null && yLow != null) {
                    drawLabelChip(ctx, `${name} low ${fmtPx(band.low)}`, midX, yLow, style.low, paneW, paneH, "below", occupied);
                }
                const fromT = shortClock(band.from_london);
                const toT = shortClock(band.to_london);
                if (fromT || toT) {
                    drawLabelChip(ctx, [fromT, toT].filter(Boolean).join("–"), x0 + 6, y0 + 2, COLORS.text, paneW, paneH, "right", occupied);
                }
            });
        }

        function drawOverlay() {
            const width = overlay.clientWidth;
            const height = overlay.clientHeight;
            ctx.clearRect(0, 0, width, height);
            const occupied = [];
            const compact = height < 280 || width < 560;
            drawRangeBands(width, height, occupied, !compact);

            const spacing = chart.timeScale().options().barSpacing || 6;
            for (let i = 0; i < candles.length; i += 1) {
                const bar = candles[i];
                const pos = coord(bar.epoch, bar.c);
                if (!pos) {
                    continue;
                }
                const rvol = rvols[i];
                const hot = rvol != null && rvol > 1.3;
                const radius = Math.max(1.6, Math.min(9, (volumes[i] / maxVol) * Math.max(4, spacing * 0.7)));
                ctx.beginPath();
                ctx.arc(pos.x, pos.y, radius, 0, Math.PI * 2);
                ctx.fillStyle = hot ? COLORS.bubbleHot : COLORS.bubble;
                ctx.fill();
            }

            const entryPos = coord(payload.entry_time, payload.entry);
            const exitPos = coord(payload.exit_time, payload.exit);
            const excursions = payload.excursions || {};
            const maePos = coord(excursions.mae_epoch, excursions.mae_price);
            const mfePos = coord(excursions.mfe_epoch, excursions.mfe_price);
            const eventFont = compact
                ? "bold 10px Segoe UI, Roboto, Arial, sans-serif"
                : "bold 11px Segoe UI, Roboto, Arial, sans-serif";

            if (entryPos && exitPos) {
                drawWiredCurve(ctx, entryPos.x, entryPos.y, exitPos.x, exitPos.y, rule.col, 1.6, true, 1, height);
            }
            if (entryPos && maePos) {
                drawWiredCurve(ctx, entryPos.x, entryPos.y, maePos.x, maePos.y, COLORS.mae, 1.15, true, 0.7, height);
            }
            if (entryPos && mfePos) {
                drawWiredCurve(ctx, entryPos.x, entryPos.y, mfePos.x, mfePos.y, COLORS.mfe, 1.15, true, 0.85, height);
            }
            (payload.levels || []).forEach((level) => {
                if (!entryPos || level.price == null) {
                    return;
                }
                if (level.id !== "stop" && level.id !== "target" && level.id !== "invalidation") {
                    return;
                }
                const endX = exitPos ? (entryPos.x + exitPos.x) / 2 : entryPos.x + 36;
                const end = { x: endX, y: series.priceToCoordinate(Number(level.price)) };
                if (end.y == null) {
                    return;
                }
                const color = levelStyle(level).color;
                drawWiredCurve(ctx, entryPos.x, entryPos.y, end.x, end.y, color, 1, true, 0.45, height);
            });

            if (excursions.mae_price != null && maePos) {
                const label = `MAE ${fmtPx(excursions.mae)}${excursions.mae_atr != null ? ` · ${excursions.mae_atr} ATR` : ""}`;
                ctx.beginPath();
                ctx.moveTo(maePos.x, maePos.y - 5);
                ctx.lineTo(maePos.x + 4.5, maePos.y);
                ctx.lineTo(maePos.x, maePos.y + 5);
                ctx.lineTo(maePos.x - 4.5, maePos.y);
                ctx.closePath();
                ctx.fillStyle = COLORS.mae;
                ctx.fill();
                drawLabelChip(ctx, label, maePos.x, maePos.y, COLORS.mae, width, height, maePos.x < 80 ? "right" : "left", occupied);
            }
            if (excursions.mfe_price != null && mfePos) {
                const label = `MFE ${fmtPx(excursions.mfe)}${excursions.mfe_atr != null ? ` · ${excursions.mfe_atr} ATR` : ""}`;
                ctx.beginPath();
                ctx.moveTo(mfePos.x, mfePos.y - 5);
                ctx.lineTo(mfePos.x + 4.5, mfePos.y);
                ctx.lineTo(mfePos.x, mfePos.y + 5);
                ctx.lineTo(mfePos.x - 4.5, mfePos.y);
                ctx.closePath();
                ctx.fillStyle = COLORS.mfe;
                ctx.fill();
                drawLabelChip(ctx, label, mfePos.x, mfePos.y, COLORS.mfe, width, height, mfePos.x < 80 ? "right" : "left", occupied);
            }

            const markR = Math.max(8, Math.min(14, (chart.timeScale().options().barSpacing || 6) * 1.35));
            const confirm = confirmationBand(payload);
            if (confirm) {
                const fromT = confirm.from_epoch;
                const toT = confirm.to_epoch || fromT;
                const midT = fromT != null && toT != null ? (Number(fromT) + Number(toT)) / 2 : fromT;
                const midP = confirm.mid != null
                    ? confirm.mid
                    : (confirm.high != null && confirm.low != null
                        ? (Number(confirm.high) + Number(confirm.low)) / 2
                        : (confirm.high != null ? confirm.high : confirm.low));
                // Sit the C badge on the confirmation bar, offset from entry if they share a time.
                let badgeEpoch = toT != null ? toT : midT;
                if (payload.entry_time != null && badgeEpoch != null && Math.abs(Number(badgeEpoch) - Number(payload.entry_time)) < 60) {
                    badgeEpoch = toT;
                }
                const badgePos = coord(badgeEpoch, midP);
                if (badgePos) {
                    const size = Math.max(14, Math.min(18, markR + 6));
                    let bx = badgePos.x;
                    let by = badgePos.y;
                    if (entryPos && Math.hypot(bx - entryPos.x, by - entryPos.y) < size + markR + 6) {
                        bx = badgePos.x + size + 8;
                    }
                    ctx.save();
                    ctx.beginPath();
                    if (ctx.roundRect) {
                        ctx.roundRect(bx - size / 2, by - size / 2, size, size, 3);
                    } else {
                        ctx.rect(bx - size / 2, by - size / 2, size, size);
                    }
                    ctx.fillStyle = "#eaf0ff";
                    ctx.fill();
                    ctx.lineWidth = 1.6;
                    ctx.strokeStyle = COLORS.donchian;
                    ctx.stroke();
                    ctx.fillStyle = "#2459c9";
                    ctx.font = `bold ${Math.round(size * 0.72)}px Segoe UI, Arial, sans-serif`;
                    ctx.textAlign = "center";
                    ctx.textBaseline = "middle";
                    ctx.fillText("C", bx, by + 0.5);
                    ctx.restore();
                    const when = [shortClock(confirm.from_london), shortClock(confirm.to_london)].filter(Boolean).join("–");
                    const prices = (confirm.low != null || confirm.high != null)
                        ? `${fmtPx(confirm.low)}–${fmtPx(confirm.high)}`
                        : "";
                    const confirmText = compact
                        ? `Confirmation ${when}`.trim()
                        : `Confirmation ${when}${prices ? ` · ${prices}` : ""}`.trim();
                    drawLabelChip(ctx, confirmText, bx, by, COLORS.donchian, width, height, "right", occupied, { font: eventFont, maxNudge: 4 });
                }
            }

            const kind = exitKind(payload);
            if (exitPos) {
                const exitR = markR * 0.95;
                drawExitMark(ctx, kind, exitPos.x, exitPos.y, exitR);
                ctx.fillStyle = rule.col;
                ctx.fillRect(exitPos.x - 1.5, exitPos.y - exitR - 6, 3, 3);
                const reason = EXIT_LABEL[kind] || kind || "closed";
                const when = shortClock(payload.exit_london) || clockLabel(payload.exit_time);
                const pnlText = fmtPnl(payload.pnl, payload.pnl_currency || payload.currency);
                const exitBits = [`Exit ${fmtPx(payload.exit)}`, when, reason];
                if (pnlText) {
                    exitBits.push(pnlText);
                }
                const exitLabel = compact
                    ? [`Exit ${fmtPx(payload.exit)}`, reason, pnlText].filter(Boolean).join(" · ")
                    : exitBits.filter(Boolean).join(" · ");
                const exitColor = kind === "stop" ? COLORS.stop : kind === "target" ? COLORS.target : COLORS.title;
                drawLabelChip(ctx, exitLabel, exitPos.x, exitPos.y, exitColor, width, height, exitPos.x < width * 0.55 ? "right" : "left", occupied, { font: eventFont, maxNudge: 4 });
            }

            const glyph = entryGlyphPos(entryPos, markR, height);
            if (glyph) {
                ctx.save();
                ctx.strokeStyle = rule.col;
                ctx.lineWidth = 1.2;
                ctx.setLineDash([]);
                ctx.beginPath();
                ctx.moveTo(glyph.priceX, glyph.priceY);
                ctx.lineTo(glyph.x, glyph.y);
                ctx.stroke();
                ctx.fillStyle = rule.col;
                ctx.fillRect(glyph.priceX - 3, glyph.priceY - 0.5, 6, 1.5);
                drawGlyph(ctx, rule.shape, glyph.x, glyph.y, markR, long);
                ctx.fillStyle = rule.col;
                ctx.fill();
                ctx.lineWidth = 1.8;
                ctx.strokeStyle = "#000000";
                ctx.stroke();
                ctx.lineWidth = 1;
                ctx.strokeStyle = "#ffffff";
                ctx.stroke();
                ctx.restore();
                const when = shortClock(payload.entry_london) || clockLabel(payload.entry_time);
                const dir = String(payload.direction || "").toUpperCase();
                const entryLabel = compact
                    ? `Entry ${fmtPx(payload.entry)} · ${when}`.trim()
                    : `Entry ${fmtPx(payload.entry)} · ${when} · ${dir}`.trim();
                const prefer = glyph.x < width * 0.45 ? "right" : "left";
                drawLabelChip(ctx, entryLabel, glyph.x, glyph.y, rule.col, width, height, prefer, occupied, { font: eventFont, maxNudge: 4 });
            }
        }

        function closeModal() {
            if (!expanded) {
                return;
            }
            expanded = false;
            document.removeEventListener("keydown", onKey);
            chrome.preview.appendChild(chrome.stage);
            if (modal) {
                modal.remove();
                modal = null;
            }
            if (backdrop) {
                backdrop.remove();
                backdrop = null;
            }
            document.body.style.overflow = "";
            resize();
        }

        function onKey(event) {
            if (event.key === "Escape") {
                event.preventDefault();
                closeModal();
            }
        }

        function openModal() {
            if (expanded) {
                resize();
                return;
            }
            expanded = true;
            backdrop = document.createElement("div");
            backdrop.className = "review-chart-backdrop";
            backdrop.addEventListener("click", closeModal);
            modal = document.createElement("div");
            modal.className = "review-chart-modal";
            modal.setAttribute("role", "dialog");
            modal.setAttribute("aria-label", chrome.title || "Trade chart");
            const head = document.createElement("div");
            head.className = "review-chart-modal-head";
            const modalTitle = document.createElement("div");
            modalTitle.className = "review-chart-title";
            modalTitle.textContent = chrome.title || "Trade chart";
            const modalActions = document.createElement("div");
            modalActions.className = "review-chart-actions";
            const modalReset = document.createElement("button");
            modalReset.type = "button";
            modalReset.className = "review-chart-reset";
            modalReset.textContent = "Reset";
            const closeBtn = document.createElement("button");
            closeBtn.type = "button";
            closeBtn.className = "review-chart-close";
            closeBtn.setAttribute("aria-label", "Close chart");
            closeBtn.textContent = "\u00d7";
            modalReset.addEventListener("click", (event) => {
                event.preventDefault();
                event.stopPropagation();
                fitWindow();
                scheduleDraw();
            });
            closeBtn.addEventListener("click", (event) => {
                event.preventDefault();
                event.stopPropagation();
                closeModal();
            });
            modalActions.appendChild(modalReset);
            modalActions.appendChild(closeBtn);
            head.appendChild(modalTitle);
            head.appendChild(modalActions);
            const modalStage = document.createElement("div");
            modalStage.className = "review-chart-modal-stage";
            modal.appendChild(head);
            modal.appendChild(modalStage);
            const origin = chrome.preview.getBoundingClientRect();
            modal.style.left = `${origin.left}px`;
            modal.style.top = `${origin.top}px`;
            modal.style.width = `${Math.max(160, origin.width)}px`;
            modal.style.height = `${Math.max(120, origin.height)}px`;
            modal.style.transform = "none";
            document.body.appendChild(backdrop);
            document.body.appendChild(modal);
            modalStage.appendChild(chrome.stage);
            document.body.style.overflow = "hidden";
            document.addEventListener("keydown", onKey);
            requestAnimationFrame(() => {
                backdrop.classList.add("is-open");
                modal.classList.add("is-open");
                if (window.matchMedia && window.matchMedia("(max-width: 960px)").matches) {
                    modal.style.left = "0";
                    modal.style.right = "0";
                    modal.style.top = "0";
                    modal.style.bottom = "calc(30dvh + 12px)";
                    modal.style.width = "auto";
                    modal.style.height = "auto";
                    modal.style.transform = "none";
                } else {
                    layoutExpandedModal();
                }
                resize();
                [80, 220, 400, 700, 1100].forEach((ms) => {
                    setTimeout(() => {
                        resize();
                        scheduleDraw();
                    }, ms);
                });
            });
        }

        function compositeToBlob() {
            if (typeof chart.takeScreenshot !== "function") {
                return Promise.reject(new Error("Chart screenshot is not available."));
            }
            drawOverlay();
            const shot = chart.takeScreenshot();
            if (!shot || !shot.width || !shot.height) {
                return Promise.reject(new Error("Chart screenshot was empty."));
            }
            const out = document.createElement("canvas");
            out.width = shot.width;
            out.height = shot.height;
            const octx = out.getContext("2d");
            octx.fillStyle = COLORS.bg;
            octx.fillRect(0, 0, out.width, out.height);
            octx.drawImage(shot, 0, 0);
            if (overlay.width && overlay.height) {
                octx.drawImage(overlay, 0, 0, out.width, out.height);
            }
            return new Promise((resolve, reject) => {
                out.toBlob((blob) => {
                    if (!blob || blob.size < 800) {
                        reject(new Error("Chart image was blank."));
                        return;
                    }
                    resolve(blob);
                }, "image/png");
            });
        }

        async function waitUntilOverlayReady(timeoutMs) {
            const deadline = performance.now() + (timeoutMs || 1800);
            resize();
            fitWindow();
            drawOverlay();
            while (performance.now() < deadline) {
                const entryPos = coord(payload.entry_time, payload.entry);
                const exitPos = coord(payload.exit_time, payload.exit);
                if (entryPos || exitPos) {
                    drawOverlay();
                    await waitFrames(2);
                    drawOverlay();
                    return true;
                }
                await waitFrames(1);
                await new Promise((resolve) => setTimeout(resolve, 40));
                resize();
                fitWindow();
            }
            drawOverlay();
            return false;
        }

        async function capturePng() {
            const size = modalStageSize();
            if (expanded && chrome.stage.clientWidth >= 800 && chrome.stage.clientHeight >= 500) {
                await waitUntilOverlayReady(1200);
                return compositeToBlob();
            }
            const originParent = chrome.stage.parentNode;
            const placeholder = document.createElement("div");
            placeholder.className = "review-chart-stage-placeholder";
            placeholder.style.height = `${chrome.stage.clientHeight || 200}px`;
            placeholder.style.width = "100%";
            const holder = document.createElement("div");
            holder.className = "review-chart-snapshot-host";
            holder.setAttribute("aria-hidden", "true");
            holder.style.width = `${size.width}px`;
            holder.style.height = `${size.height}px`;
            if (originParent) {
                originParent.insertBefore(placeholder, chrome.stage);
            }
            holder.appendChild(chrome.stage);
            document.body.appendChild(holder);
            try {
                resize();
                fitWindow();
                await waitUntilOverlayReady(1800);
                return await compositeToBlob();
            } finally {
                if (placeholder.parentNode) {
                    placeholder.parentNode.insertBefore(chrome.stage, placeholder);
                    placeholder.remove();
                } else if (originParent) {
                    originParent.appendChild(chrome.stage);
                }
                holder.remove();
                resize();
                scheduleDraw();
            }
        }

        chrome.reset.addEventListener("click", (event) => {
            event.preventDefault();
            event.stopPropagation();
            fitWindow();
            scheduleDraw();
        });
        chrome.download.addEventListener("click", async (event) => {
            event.preventDefault();
            event.stopPropagation();
            try {
                const blob = await capturePng();
                if (!blob) {
                    return;
                }
                const url = URL.createObjectURL(blob);
                const link = document.createElement("a");
                link.href = url;
                link.download = snapshotFilename(chrome.title);
                document.body.appendChild(link);
                link.click();
                link.remove();
                window.setTimeout(() => URL.revokeObjectURL(url), 2000);
            } catch (error) {
                console.warn("Unable to download the trade chart image.", error);
            }
        });
        chrome.copyImage.addEventListener("click", async (event) => {
            event.preventDefault();
            event.stopPropagation();
            const canWrite = Boolean(
                window.isSecureContext
                && navigator.clipboard
                && typeof navigator.clipboard.write === "function"
                && typeof window.ClipboardItem === "function"
            );
            if (!canWrite) {
                chrome.copyImage.title = "This browser can't copy the chart image; use Download instead";
                return;
            }
            try {
                const blob = await capturePng();
                if (!blob) {
                    return;
                }
                await navigator.clipboard.write([
                    new ClipboardItem({ "image/png": Promise.resolve(blob) }),
                ]);
                const previous = "Copy chart image only";
                chrome.copyImage.title = "Copied chart image";
                chrome.copyImage.setAttribute("aria-label", "Copied chart image");
                window.setTimeout(() => {
                    chrome.copyImage.title = previous;
                    chrome.copyImage.setAttribute("aria-label", "Copy chart image");
                }, 1600);
            } catch (error) {
                console.warn("Unable to copy the trade chart image.", error);
                chrome.copyImage.title = "Could not copy the chart image; use Download instead";
            }
        });
        chrome.expand.addEventListener("click", (event) => {
            event.preventDefault();
            event.stopPropagation();
            openModal();
        });
        chrome.preview.addEventListener("click", (event) => {
            if (event.target.closest("button")) {
                return;
            }
            openModal();
        });

        chart.timeScale().subscribeVisibleTimeRangeChange(scheduleDraw);
        chart.timeScale().subscribeVisibleLogicalRangeChange(scheduleDraw);
        if (typeof chart.subscribeCrosshairMove === "function") {
            chart.subscribeCrosshairMove(scheduleDraw);
        }

        let liveDraw = 0;
        function startLiveDraw() {
            if (liveDraw) {
                return;
            }
            const tick = () => {
                drawOverlay();
                liveDraw = requestAnimationFrame(tick);
            };
            liveDraw = requestAnimationFrame(tick);
        }
        function stopLiveDraw() {
            if (liveDraw) {
                cancelAnimationFrame(liveDraw);
                liveDraw = 0;
            }
            scheduleDraw();
        }
        chrome.host.addEventListener("pointerdown", startLiveDraw);
        chrome.host.addEventListener("touchstart", startLiveDraw, { passive: true });
        chrome.host.addEventListener("wheel", scheduleDraw, { passive: true });
        window.addEventListener("pointerup", stopLiveDraw);
        window.addEventListener("pointercancel", stopLiveDraw);
        window.addEventListener("touchend", stopLiveDraw);
        window.addEventListener("touchcancel", stopLiveDraw);

        const ro = new ResizeObserver(() => resize());
        ro.observe(chrome.stage);
        resize();
        [0, 50, 200, 500].forEach((ms) => setTimeout(scheduleDraw, ms));

        return {
            destroy() {
                closeModal();
                stopLiveDraw();
                window.removeEventListener("pointerup", stopLiveDraw);
                window.removeEventListener("pointercancel", stopLiveDraw);
                window.removeEventListener("touchend", stopLiveDraw);
                window.removeEventListener("touchcancel", stopLiveDraw);
                ro.disconnect();
                chart.remove();
            },
            open: openModal,
            close: closeModal,
            capturePng,
            chart,
            overlayCoord: coord,
        };
    }

    function showMessage(container, text, isError) {
        container.classList.add("review-chart");
        container.replaceChildren();
        const p = document.createElement("div");
        p.className = isError ? "review-chart-status" : "review-chart-foot";
        p.textContent = text;
        container.appendChild(p);
    }

    async function mount(container, options) {
        const opts = options || {};
        const tradeId = String(opts.tradeId || "").trim();
        if (!container) {
            return null;
        }
        if (!tradeId) {
            showMessage(container, "No trade id is available for this chart.", true);
            return null;
        }
        showMessage(container, "Loading chart…", false);
        try {
            const response = await fetch(opts.url, { credentials: "include", headers: { Accept: "application/json" } });
            if (response.status === 401) {
                showMessage(container, "Sign in to load the trade chart.", true);
                return null;
            }
            if (response.status === 404) {
                showMessage(container, "No chart data was found for this trade.", true);
                return null;
            }
            if (!response.ok) {
                showMessage(container, "The trade chart could not be loaded right now.", true);
                return null;
            }
            const payload = await response.json();
            const LWC = await ensureLibrary(opts.librarySrc || appScriptUrl("/static/vendor/lightweight-charts/lightweight-charts.standalone.production.js"));
            return renderChart(LWC, container, payload);
        } catch (error) {
            showMessage(container, "The trade chart could not be loaded right now.", true);
            return null;
        }
    }

    function attach(expander, options) {
        if (!expander || expander.dataset.chartBound === "1") {
            return;
        }
        expander.dataset.chartBound = "1";
        let mountEl = expander.querySelector(":scope > .review-chart");
        if (!mountEl) {
            mountEl = document.createElement("div");
            mountEl.className = "review-chart";
            const fullWrap = expander.querySelector(".review-full");
            if (fullWrap) {
                expander.insertBefore(mountEl, fullWrap);
            } else {
                expander.appendChild(mountEl);
            }
        }
        let handle = null;
        let mounting = null;
        const rememberHandle = (result) => {
            handle = result || null;
            if (handle) {
                mountEl.__hollyChartHandle = handle;
                expander.__hollyChartHandle = handle;
            }
            return handle;
        };
        const ensureHandle = () => {
            if (handle && typeof handle.capturePng === "function") {
                return Promise.resolve(handle);
            }
            if (mounting) {
                return mounting;
            }
            mountEl.dataset.loaded = "1";
            mounting = mount(mountEl, options).then((result) => {
                mounting = null;
                return rememberHandle(result);
            }).catch((error) => {
                mounting = null;
                throw error;
            });
            return mounting;
        };
        const load = () => {
            if (handle) {
                handle.open();
                return;
            }
            ensureHandle().then((result) => {
                if (result && expander.open && typeof result.open === "function") {
                    result.open();
                }
            });
        };
        expander.__captureChartPng = async () => {
            const ready = await ensureHandle();
            if (!ready || typeof ready.capturePng !== "function") {
                return null;
            }
            return ready.capturePng();
        };
        expander.addEventListener("toggle", () => {
            if (expander.open) {
                load();
            } else if (handle) {
                handle.close();
            }
        });
        if (expander.open) {
            load();
        }
    }

    root.HollyTradeChart = {
        mount,
        attach,
        ensureLibrary,
        modalStageSize,
        render(container, payload) {
            if (!root.LightweightCharts) {
                throw new Error("Chart library is not loaded.");
            }
            const handle = renderChart(root.LightweightCharts, container, payload);
            if (handle && container) {
                container.__hollyChartHandle = handle;
            }
            return handle;
        },
        capture(target) {
            if (!target) {
                return Promise.resolve(null);
            }
            if (typeof target.__captureChartPng === "function") {
                return target.__captureChartPng();
            }
            const handle = target.__hollyChartHandle
                || (target.querySelector && (target.querySelector(".review-chart") || {}).__hollyChartHandle);
            if (handle && typeof handle.capturePng === "function") {
                return handle.capturePng();
            }
            return Promise.resolve(null);
        },
    };
})(window);
