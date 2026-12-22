import test from "node:test";
import assert from "node:assert/strict";
import { acceptPage, progressPercent, progressQuery } from "../src/progressQuery.ts";

test("名称按原文编码，数字和带井号的编号精确查询，可组合状态与游标", () => {
  const query = new URLSearchParams(progressQuery(" Python 函数 & 100%_ ", "PASSED", 8));
  assert.deepEqual(Object.fromEntries(query), { title: "Python 函数 & 100%_", status: "PASSED", after_position: "8" });
  assert.equal(progressQuery("#23", ""), "task_id=23");
  assert.equal(progressQuery(" 023 ", "IN_PROGRESS"), "task_id=23&status=IN_PROGRESS");
  assert.equal(progressQuery(" ", ""), "");
  assert.throws(() => progressQuery("0", ""));
  assert.throws(() => progressQuery("2147483648", ""));
});

test("空计划为零，未全部通过时不显示百分之百", () => {
  assert.equal(progressPercent(0, 0), 0);
  assert.equal(progressPercent(18, 60), 30);
  assert.equal(progressPercent(999, 1000), 99);
  assert.equal(progressPercent(3, 3), 100);
});

const first = { project_id: 2, plan_id: 4, passed: 18, total: 60, items: [{ id: 12, position: 3 }], next_after_position: 3 };
const second = { ...first, items: [{ id: 7, position: 9 }], next_after_position: null };

test("下一页按计划位置追加，重新筛选时替换列表，百分比沿用全计划统计", () => {
  const result = acceptPage(first, second, 2, 4, 3);
  assert.deepEqual(result.items.map((item) => item.id), [12, 7]);
  assert.equal(result.next_after_position, null);
  assert.equal(progressPercent(result.passed, result.total), 30);
  assert.deepEqual(acceptPage(result, first, 2, 4, 0), first);
  assert.equal(first.items.length, 1);
});

test("拒绝错项目、错计划、失效游标及倒序页", () => {
  assert.throws(() => acceptPage(null, first, 5, 4, 0));
  assert.throws(() => acceptPage(null, first, 2, 6, 0));
  assert.throws(() => acceptPage(first, second, 2, 4, 2));
  assert.throws(() => acceptPage(first, first, 2, 4, 3));
  assert.throws(() => acceptPage(null, { ...first, next_after_position: 99 }, 2, 4, 0));
});
