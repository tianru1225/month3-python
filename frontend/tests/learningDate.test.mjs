import assert from "node:assert/strict";
import test from "node:test";
import { carryoverLabel, learningDate } from "../src/learningTasks.ts";

test("学习日按 UTC+8 跨年，与设备时区无关", () => {
  assert.equal(learningDate(new Date("2026-12-31T15:59:59.999Z")), "2026-12-31");
  assert.equal(learningDate(new Date("2026-12-31T16:00:00Z")), "2027-01-01");
});

test("只给过去排期且尚未通过的任务显示顺延原因", () => {
  const label = (scheduled_date, status = "DRAFT") =>
    carryoverLabel({ scheduled_date, status }, "2026-12-16");
  assert.equal(label("2026-11-29", "REVISION_REQUIRED"), "原定 2026-11-29，未通过，顺延至今天");
  assert.equal(label("2026-11-29", "PASSED"), "");
  assert.equal(label("2026-12-16"), "");
  assert.equal(label("2026-12-17"), "");
  assert.equal(label(null), "");
});
