import { useCallback, useEffect, useRef, useState } from "react";
import { ApiRequestError, getJson, postJson } from "./api/client";
import type { Task } from "./api/client";
import "./planPreview.css";

type PreviewTask = Omit<Task, "prerequisites" | "prerequisites_complete"> & {
  prerequisite_task_ids: number[];
};
export type Preview = {
  plan: {
    id: number;
    project_id: number;
    updated_at: string;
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

export default function PlanPreview({ token, projectId, planId, generating = false, snapshot, onStarted, onContinue, onStarting }: {
  token: string; projectId: number; planId: number; generating?: boolean;
  snapshot?: Preview; onStarted?: () => void; onContinue?: () => void; onStarting?: (value: boolean) => void;
}) {
  const [preview, setPreview] = useState<Preview | null>(snapshot ?? null);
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

  const embedded = Boolean(snapshot);
  useEffect(() => {
    setNotice("");
    if (!embedded) void load();
    return () => {
      currentRequest.current?.abort();
      currentRequest.current = null;
    };
  }, [load, embedded]);

  // Project navigation already fetches a full preview. Keep direct links independent.
  useEffect(() => {
    if (snapshot && !currentRequest.current) {
      setPreview(snapshot);
      setError("");
    }
  }, [snapshot]);

  const start = async () => {
    if (!preview?.can_start || currentRequest.current || preview.plan.locked_at || generating) return;
    const controller = new AbortController();
    currentRequest.current = controller;
    const timer = window.setTimeout(() => controller.abort(), 15_000);
    onStarting?.(true);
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
        onStarting?.(false);
      }
    }
  };

  const locked = Boolean(preview?.plan.locked_at);
  return <section className="plan-preview" aria-label="学习计划" aria-busy={busy}>
    {!snapshot && <header className="plan-preview-header">
      <h1>学习计划</h1>
      <button className="secondary-button" type="button" disabled={busy} onClick={() => void load()}>刷新预览</button>
    </header>}
    {error && <p className="form-error" role="alert">{error}</p>}
    {notice && <p className="plan-preview-notice" role="status">{notice}</p>}
    {busy && <p role="status">正在处理，请稍候…</p>}
    {preview && <>
      <div className="plan-overview">
        <span className="status-pill status-ready">{locked ? "已固定" : "待确认"}</span>
        <span>{preview.tasks.length} 项任务 · 预计 {preview.tasks.reduce((sum, task) => sum + task.estimated_minutes, 0)} 分钟</span>
        {locked && onContinue && <button type="button" className="primary-button" disabled={busy} onClick={onContinue}>继续学习 →</button>}
      </div>
      {preview.plan.content.lifecycle_fixture === true && <p className="example-note">这是专门创建的验收计划，未调用模型生成。</p>}
      {preview.adjustment_direction && <details><summary>本次调整方向</summary><p>{preview.adjustment_direction}</p></details>}
      <ol className="plan-preview-tasks">
        {preview.tasks.map(task => <li key={task.id}>
          <details>
            <summary>
              <span className="plan-index">{task.position}</span><strong>{task.title}</strong>
              <small>{task.scheduled_date ? "原定 " + task.scheduled_date : "未排期"}</small>
              <small>{task.estimated_minutes} 分钟</small>
            </summary>
            <div className="plan-requirements">
              <strong>学习目标</strong><p>{task.objective}</p><p>{task.instructions}</p>
              <ol>{task.steps.map((step, index) => <li key={index}>{step}</li>)}</ol>
              <strong>提交成果</strong><p>{task.deliverable}</p>
              <strong>验收标准</strong><ul>{task.acceptance_criteria.map((item, index) => <li key={index}>{item}</li>)}</ul>
              {task.prerequisite_task_ids.length > 0 && <p>前置任务：{task.prerequisite_task_ids.map(id => preview.tasks.find(item => item.id === id)?.title || `任务 #${id}`).join("、")}</p>}
            </div>
          </details>
        </li>)}
      </ol>
      {!preview.tasks.length && <p>计划还没有任务，补全后才能开始。</p>}
      {!locked && <div className="plan-overview">
        <span>开始后计划将固定，无法整份重新生成。</span>
        <button className="primary-button" type="button" disabled={busy || generating || !preview.can_start || !preview.tasks.length} onClick={() => void start()}>开始学习，固定计划</button>
      </div>}
    </>}
  </section>;
}
