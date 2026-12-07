const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");

const {
    renderGanttItem,
    formatGanttTooltip,
} = require(path.resolve(__dirname, "../../../../src/hexaqueue_dashboard/adapters/static/history_timeline.js"));

test("renderGanttItem clips bar to coordSys and enforces 4px minimum width", () => {
    const values = [0, 1000, 1001, 1]; // running segment (kind=1)
    const api = {
        value: (idx) => values[idx],
        coord: ([x, y]) => [x === 1000 ? 100 : 101, 50 + y * 20],
        size: () => [0, 20],
        style: (s) => s,
    };
    const params = { coordSys: { x: 0, y: 0, width: 500, height: 300 } };

    const item = renderGanttItem(params, api);
    assert.ok(item !== null);
    assert.equal(item.type, "rect");
    assert.equal(item.shape.width, 4);
    assert.equal(item.style.fill, "#10b981");
});

test("renderGanttItem returns null when bar is outside coordSys", () => {
    const values = [0, 1000, 1100, 0];
    const api = {
        value: (idx) => values[idx],
        coord: ([x, y]) => [x === 1000 ? -200 : -150, 50 + y * 20],
        size: () => [0, 20],
        style: (s) => s,
    };
    const params = { coordSys: { x: 0, y: 0, width: 500, height: 300 } };

    assert.equal(renderGanttItem(params, api), null);
});

test("renderGanttItem applies dashed border for voluntary hold (kind=2)", () => {
    const values = [1, 100, 200, 2];
    const api = {
        value: (idx) => values[idx],
        coord: ([x, _y]) => [x, 80],
        size: () => [0, 30],
        style: (s) => s,
    };
    const params = { coordSys: { x: 0, y: 0, width: 500, height: 300 } };

    const item = renderGanttItem(params, api);
    assert.equal(item.style.fill, "#f59e0b");
    assert.deepEqual(item.style.lineDash, [4, 2]);
});

test("formatGanttTooltip formats job and run metadata cleanly", () => {
    const jobTip = formatGanttTooltip({
        data: {
            meta: {
                job_id: "job-1",
                job_name: "pytest",
                run_id: "run-9",
                workers: ["w-1"],
                pending_s: 12,
                run_s: 45,
                hold_count: 0,
                hold_s: 0,
                preempt_count: 1,
                outcome: "COMPLETED",
            },
        },
    });
    assert.match(jobTip, /<b>pytest<\/b> \(job-1\)/);
    assert.match(jobTip, /Worker\(s\): w-1/);
    assert.match(jobTip, /Outcome: COMPLETED/);

    const runTip = formatGanttTooltip({ data: { meta: { run_id: "run-9" } } });
    assert.equal(runTip, "<b>Run:</b> run-9");
});
