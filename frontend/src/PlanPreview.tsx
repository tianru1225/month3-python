import { useCallback, useEffect, useRef, useState } from "react";
import { ApiRequestError, getJson, postJson } from "./api/client";
import type { Task } from "./api/client";
import "./planPreview.css";

type PreviewTask = Omit<Task, "prerequisites" | "prerequisites_complete"> & {
  prerequisite_task_ids: number[];
};
type Preview = {
  plan: {
    id: number;
    project_id: number;
    locked_at: string | null;
    content: Record<string, unknown>;
  };
  tasks: PreviewTask[];
  can_start: boolean;
  adjustment_direction: string;
};

function message(error: unknown): string {
  if (error instanceof ApiRequestError && error.status === 401) return "登录已过期，请返回登录后重试。";
  return error instanceof Error ? error.message : "请求失败，请稍后重试。";
}

export default function PlanPreview({ token, projectId, planId, generating = false, onStarted }: {
  token: string; projectId: number; planId: number; generating?: boolean;
  onStarted?: () => void;
}) {
  const [preview, setPreview] = useState<Preview | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const currentRequest = useRef<AbortController | null>(null);
  const path = `/projects/${projectId}/plans/${planId}`;

  const load = useCallback(async () => {
    currentRequest.current?.abort();
    const controller = new AbortController();
    currentRequest.current = controller;
    const timer = window.setTimeout(() => controller.abort(), 15_000);
    setBusy(true);
    setError("");
    setPreview(null);
    try {
      const value = await getJson<Preview>(`${path}/preview`, token, controller.signal);
      if (currentRequest.current !== controller) return;
      if (value.plan.id !== planId || value.plan.project_id !== projectId) throw new Error("计划响应不匹配，请刷新。" );
      setPreview(value);
    } catch (reason) {
      if (currentRequest.current === controller) setError(controller.signal.aborted ? "预览加载超时，请重试。" : message(reason));
    } finally {
      window.clearTimeout(timer);
      if (currentRequest.current === controller) {
        currentRequest.current = null;
        setBusy(false);
      }
    }
  }, [path, token, projectId, planId]);

  useEffect(() => {
    setNotice("");
    void load();
    return () => {
      currentRequest.current?.abort();
      currentRequest.current = null;
    };
  }, [load]);

  const start = async () => {
    if (!preview || currentRequest.current || preview.plan.locked_at || generating) return;
    const controller = new AbortController();
    currentRequest.current = controller;
    const timer = window.setTimeout(() => controller.abort(), 15_000);
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await postJson<Preview>(`${path}/start`, {}, token, controller.signal);
      if (currentRequest.current !== controller) return;
      if (result.plan.id !== planId || result.plan.project_id !== projectId || !result.plan.locked_at) throw new Error("开始结果未确认，请刷新核对。" );
      setPreview(result);
      setNotice("当前计划已固定，学习安排与进度将保留。" );
      onStarted?.();
    } catch (reason) {
      if (currentRequest.current === controller) {
        // A timeout can happen after the server committed. Re-query before retry.
        setPreview(null);
        setError(`开始结果未确认：${controller.signal.aborted ? "请求超时" : message(reason)}。请刷新预览核对，未确认前不重复提交。`);
      }
    } finally {
      window.clearTimeout(timer);
      if (currentRequest.current === controller) {
        currentRequest.current = null;
        setBusy(false);
      }
    }
  };

  return <section className="plan-preview" aria-labelledby="plan-preview-title" aria-busy={busy}>
    <header className="plan-preview-header">
      <div><p className="kicker">学习计划</p><h1 id="plan-preview-title">先看看接下来怎么学</h1></div>
      <button className="secondary-button" type="button" disabled={busy} onClick={() => void load()}>刷新预览</button>
    </header>
    {error && <p className="form-error" role="alert">{error}</p>}
    {notice && <p className="plan-preview-notice" role="status">{notice}</p>}
    {busy && <p role="status">正在处理，请稍候…</p>}
    {preview && <>
      <div className="surface-card plan-preview-summary">
        <strong>{preview.plan.locked_at ? "当前计划已固定" : "当前计划可预览"}</strong>
        <p>{preview.plan.locked_at ? "开始学习后保留当前内容；任务的顺延、排期和复习会在后续逐步接入。" : "预览不会开始学习。点击下方按钮后，将固定当前计划，之后不能整份重新生成。"}</p>
        <p>{preview.tasks.length} 项任务 · 预计 {preview.tasks.reduce((sum, task) => sum + task.estimated_minutes, 0)} 分钟，可按自己的节奏完成</p>
        {preview.plan.content.lifecycle_fixture === true && <p className="example-note">这是专门创建的验收计划，未调用模型生成。</p>}
        {preview.adjustment_direction && <p>本次调整方向：{preview.adjustment_direction}</p>}
        {!preview.plan.locked_at && <p className="workbench-caption">开始前可以在侧栏“计划预览”填写调整方向重新生成；开始后保留当前内容和学习进度。</p>}
      </div>
      <ol className="plan-preview-tasks">
        {preview.tasks.map((task) => <li key={task.id} className="surface-card">
          <div className="plan-preview-task-meta">第 {task.position} 项 · {task.estimated_minutes} 分钟 · {task.scheduled_date || "尚未排期"}</div>
          <h2>{task.title}</h2><p>{task.objective}</p>
          <details><summary>学习步骤与完成要求</summary><p>{task.instructions}</p>
            <ol>{task.steps.map((step, index) => <li key={index}>{step}</li>)}</ol>
            <p>提交成果：{task.deliverable}</p>
            <ul>{task.acceptance_criteria.map((item, index) => <li key={index}>{item}</li>)}</ul>
            {task.prerequisite_task_ids.length > 0 && <p>前置任务：{task.prerequisite_task_ids.map((id) => preview.tasks.find((item) => item.id === id)?.title || `任务 #${id}`).join("、")}</p>}
          </details>
        </li>)}
      </ol>
      {!preview.tasks.length && <p>计划还没有任务，补全后才能开始。</p>}
      {!preview.plan.locked_at && <button className="primary-button" type="button" disabled={busy || generating || !preview.can_start} onClick={() => void start()}>开始学习，固定计划</button>}
    </>}
  </section>;
}