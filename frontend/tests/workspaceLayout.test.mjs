import { test, after } from "node:test";
import assert from "node:assert/strict";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

// Load the actual TSX with the same React transform as the app, without a listening port.
const vite = await createServer({
  server: { middlewareMode: true, hmr: false, watch: null },
  optimizeDeps: { noDiscovery: true },
});
after(() => vite.close());
const { ProjectsPage } = await vite.ssrLoadModule("/src/App.tsx");
const { default: Panel } = await vite.ssrLoadModule("/src/ProjectPlanPanel.tsx");
const { default: Today } = await vite.ssrLoadModule("/src/RealLearningWorkspace.tsx");
const { default: Materials } = await vite.ssrLoadModule("/src/ProjectMaterials.tsx");
const render = (component, props) => renderToStaticMarkup(createElement(component, props));
const task = {
  id: 103, plan_id: 7, title: "条件判断", position: 1, scheduled_date: "2026-12-21",
  estimated_minutes: 25, status: "IN_PROGRESS", prerequisites_complete: true,
  instructions: "判断输入", objective: "掌握分支", steps: ["读取整数"],
  deliverable: "交付代码", acceptance_criteria: ["覆盖零值"], prerequisite_task_ids: [],
};
const preview = {
  plan: { id: 7, project_id: 1, locked_at: null, content: {} },
  tasks: [task, { ...task, id: 104, position: 2, title: "循环", scheduled_date: null, prerequisite_task_ids: [103] }],
  can_start: true, adjustment_direction: "",
};
const panel = (value, status = "idle", error = "") => render(Panel, {
  projectId: 1, onContinue() {}, error,
  data: { project_id: 1, preview: value, generation: { status, message: "" },
    materials: [{ material_id: 1, name: "基础.md", parse_status: "READY" }] },
});
const today = (tasks) => render(Today, { scope: "mock", projectId: 1, planId: 7, view: "overview", today: "2026-12-22", tasks });

test("今日列表保留顺延、前置和完成分组，标题中不堆叠编号", () => {
  const html = today([task, { ...task, id: 104, status: "READY", prerequisites_complete: false, scheduled_date: "2025-12-21" },
    { ...task, id: 105, status: "PASSED" }]);
  assert.match(html, /顺延自 12\/21/);
  assert.match(html, /顺延自 2025-12-21/);
  assert.match(html, /前置未完成/);
  assert.doesNotMatch(html, /可开始/);
  assert.match(html, /今日已完成 · 1/);
  assert.match(html, /待完成 2 项/);
  assert.doesNotMatch(html, /#103|task-row-number|answer-composer/);
});
test("无待办时保留历史入口", () => {
  const html = today([]);
  assert.match(html, /今天暂无待办/);
  assert.match(html, /查看全部任务/);
});
test("项目主操作与管理资料分离，只有当前可继续项目给出继续入口", () => {
  const projects = [1, 2].map(id => ({ id, name: "项目" + id, created_at: "2026-12-01T18:00:00Z" }));
  const props = { projects, currentId: 1, canContinue: true, deletingProjectId: null };
  const html = render(ProjectsPage, props);
  assert.equal(html.match(/继续学习/g)?.length, 1);
  assert.equal(html.match(/管理资料/g)?.length, 2);
  assert.match(html, /进入项目/);
  assert.match(html, /删除项目/);
  assert.doesNotMatch(render(ProjectsPage, { ...props, canContinue: false }), /继续学习/);
});
test("空项目列表仅提供一次新建操作", () => {
  const html = render(ProjectsPage, { projects: [], deletingProjectId: null, onCreateRequest() {} });
  assert.equal(html.match(/新建项目/g)?.length, 1);
  assert.match(html, /全部资料/);
});
test("项目资料保留上传前模型提示和解绑区域", () => {
  const html = render(Materials, { projectId: 1, userId: 1 });
  assert.match(html, /添加 Markdown 资料/);
  assert.match(html, /发送给已配置模型/);
  assert.match(html, /已绑定资料/);
});
test("未固定计划默认折叠调整区，保留时长、原排期、依赖与固定风险", () => {
  const html = panel(preview);
  assert.match(html, /<details class="plan-adjustment">/);
  assert.match(html, /2 项任务 · 预计 50 分钟/);
  for (const s of ["原定 2026-12-21", "未排期", "前置任务：条件判断", "覆盖零值", "无法整份重新生成"]) assert.ok(html.includes(s));
  assert.doesNotMatch(html, /刷新预览|继续学习/);
});
test("固定计划移除重新生成和开始入口，保留查看与继续", () => {
  const html = panel({ ...preview, plan: { ...preview.plan, locked_at: "2026-12-22" } });
  assert.match(html, /继续学习/);
  assert.match(html, /已固定/);
  assert.doesNotMatch(html, /重新生成|开始学习，固定计划|调整计划|后续逐步接入/);
});
test("生成中、无任务、不可开始或刷新失败时禁止固定计划", () => {
  for (const html of [panel(preview, "queued"), panel({ ...preview, tasks: [] }),
    panel({ ...preview, can_start: false }), panel(preview, "idle", "网络异常")]) {
    assert.match(html, /<button[^>]*disabled[^>]*>开始学习，固定计划/);
  }
});
test("尚无计划时展开首次生成表单", () => {
  const html = panel(null);
  assert.match(html, /<details open="" class="plan-adjustment">/);
  assert.match(html, /准备第一份学习计划/);
  assert.doesNotMatch(html, /开始学习，固定计划/);
});
