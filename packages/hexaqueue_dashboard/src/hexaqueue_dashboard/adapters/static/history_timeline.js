/**
 * ECharts Gantt renderItem and tooltip formatters for History Explorer Timeline.
 *
 * Pure JS (no global `echarts` reference) so it works under NiceGUI's ESM
 * ECharts loader and can be syntax-checked and unit-tested directly in Node.
 */

const SEGMENT_COLORS = ["#38bdf8", "#10b981", "#f59e0b"];

/**
 * Custom series renderItem for Gantt lifecycle bars (pending, running, hold).
 *
 * @param {object} params ECharts custom series params (includes `coordSys`).
 * @param {object} api ECharts custom series API (`value`, `coord`, `size`, `style`).
 * @returns {object|null} ECharts rect element descriptor or null if clipped out.
 */
function renderGanttItem(params, api) {
    const categoryIndex = api.value(0);
    const start = api.coord([api.value(1), categoryIndex]);
    const end = api.coord([api.value(2), categoryIndex]);
    const kind = api.value(3);
    const height = api.size([0, 1])[1] * 0.56;
    const width = Math.max(4, end[0] - start[0]);
    const fill = SEGMENT_COLORS[kind] || "#94a3b8";

    const cs = params.coordSys;
    const x1 = Math.max(start[0], cs.x);
    const x2 = Math.min(start[0] + width, cs.x + cs.width);
    const y1 = Math.max(start[1] - height / 2, cs.y);
    const y2 = Math.min(start[1] + height / 2, cs.y + cs.height);
    if (x2 <= x1 || y2 <= y1) {
        return null;
    }

    const rectShape = { x: x1, y: y1, width: x2 - x1, height: y2 - y1 };
    const style = api.style({
        fill: fill,
        opacity: kind === 2 ? 0.85 : 0.92,
        stroke: kind === 2 ? "#fef3c7" : "none",
        lineWidth: kind === 2 ? 1.5 : 0,
        lineDash: kind === 2 ? [4, 2] : null,
    });
    return { type: "rect", shape: rectShape, style: style };
}

/**
 * ECharts tooltip formatter for Gantt job bars, terminal markers, and run bands.
 *
 * @param {object} params ECharts tooltip datum.
 * @returns {string} HTML tooltip content.
 */
function formatGanttTooltip(params) {
    const d = (params && params.data) || {};
    const m = d.meta || {};
    if (!m.job_id) {
        return m.run_id ? `<b>Run:</b> ${m.run_id}` : "";
    }
    const workers =
        Array.isArray(m.workers) && m.workers.length
            ? m.workers.join(", ")
            : "unassigned";
    return [
        `<b>${m.job_name}</b> (${m.job_id})`,
        `Run: ${m.run_id}`,
        `Worker(s): ${workers}`,
        `Pending: ${m.pending_s}s | Running: ${m.run_s}s`,
        `Holds: ${m.hold_count} (${m.hold_s}s) | Preemptions: ${m.preempt_count}`,
        `Outcome: ${m.outcome || m.state}`,
    ].join("<br/>");
}

if (typeof window !== "undefined") {
    window.hqRenderGanttItem = renderGanttItem;
    window.hqFormatGanttTooltip = formatGanttTooltip;
}

if (typeof module !== "undefined" && module.exports) {
    module.exports = { renderGanttItem, formatGanttTooltip };
}
