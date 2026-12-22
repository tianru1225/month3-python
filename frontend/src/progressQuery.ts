export type ProgressRow = {
  id: number;
  position: number;
  title: string;
  status: string;
  prerequisites_complete: boolean;
};

export type ProgressPage = {
  project_id: number;
  plan_id: number;
  total: number;
  passed: number;
  items: ProgressRow[];
  next_after_position: number | null;
};

export function progressQuery(input: string, status: string, after = 0): string {
  const text = input.trim();
  const params = new URLSearchParams();
  if (/^#?[0-9]+$/.test(text)) {
    const id = Number(text.replace(/^#/, ""));
    if (!Number.isInteger(id) || id < 1 || id > 2147483647) throw new Error("请输入有效的任务 ID。");
    params.set("task_id", String(id));
  } else if (text) {
    params.set("title", text);
  }
  if (status) params.set("status", status);
  if (after) params.set("after_position", String(after));
  return params.toString();
}

export function progressPercent(passed: number, total: number): number {
  if (!total) return 0;
  return passed === total ? 100 : Math.floor(100 * passed / total);
}

export function acceptPage(
  current: ProgressPage | null, next: ProgressPage, projectId: number, planId: number, after: number,
): ProgressPage {
  if (next.project_id !== projectId || next.plan_id !== planId ||
      (after && (current?.next_after_position !== after ||
        current.project_id !== projectId || current.plan_id !== planId))) {
    throw new Error("任务列表已变化，请重新查询。");
  }
  let last = after;
  for (const row of next.items) {
    if (row.position <= last) throw new Error("任务顺序已变化，请重新查询。");
    last = row.position;
  }
  if (next.next_after_position !== null && (!next.items.length || next.next_after_position !== last)) {
    throw new Error("任务分页位置无效，请重新查询。");
  }
  return after && current ? { ...next, items: [...current.items, ...next.items] } : next;
}
