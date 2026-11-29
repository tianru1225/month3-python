import { useEffect, useRef, useState } from "react";
import { postJson } from "./api/client";
import PlanPreview from "./PlanPreview";
import { generationActive } from "./useProjectPlan";
import type { ProjectPlanState } from "./useProjectPlan";

type Intent = { request_id: string; material_id: number; adjustment_direction: string };

function requestId(): string {
  // crypto.randomUUID requires HTTPS in some browsers; ECS development preview is HTTP.
  const bytes = new Uint8Array(16);
  window.crypto.getRandomValues(bytes);
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const hex = Array.from(bytes, value => value.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

export default function ProjectPlanPanel({ token, projectId, data, loading, error, paused, refresh, onStarted }: {
  token: string; projectId: number; data: ProjectPlanState | null; loading: boolean;
  error: string; paused: boolean; refresh: () => Promise<void>; onStarted: () => void;
}) {
  const [materialId, setMaterialId] = useState("");
  const [direction, setDirection] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [message, setMessage] = useState("");
  const operation = useRef<AbortController | null>(null);
  const intent = useRef<Intent | null>(null);
  const ready = data?.materials.filter(item => item.parse_status === "READY") || [];
  const generating = generationActive(data?.generation.status);
  const locked = Boolean(data?.preview?.plan.locked_at);
  useEffect(() => {
    if (!ready.some(item => String(item.material_id) === materialId)) setMaterialId(String(ready[0]?.material_id || ""));
  }, [data, materialId]);
  useEffect(() => () => { operation.current?.abort(); operation.current = null; }, []);

  const generate = async () => {
    if (!data || operation.current || generating || locked || !materialId || error) return;
    const input = { material_id: Number(materialId), adjustment_direction: direction.trim() };
    let body = intent.current;
    if (!body || body.material_id !== input.material_id || body.adjustment_direction !== input.adjustment_direction) {
      body = { request_id: requestId(), ...input };
      intent.current = body;
    }
    const controller = new AbortController();
    operation.current = controller;
    const timer = window.setTimeout(() => controller.abort(), 15_000);
    setSubmitting(true);
    setMessage("");
    try {
      const result = await postJson<ProjectPlanState["generation"]>(`/projects/${projectId}/plan-generation`, body, token, controller.signal);
      if (operation.current !== controller) return;
      intent.current = null;
      setMessage(generationActive(result.status) ? "生成请求已提交，完成前保留当前计划。可以切换页面，回来查看结果。" : result.message);
    } catch (reason) {
      if (operation.current === controller) setMessage(`提交未确认：${reason instanceof Error ? reason.message : "网络异常"}。请先查看下方状态，再决定是否重试。`);
    } finally {
      window.clearTimeout(timer);
      if (operation.current === controller) {
        await refresh();
        if (operation.current === controller) {
          operation.current = null;
          setSubmitting(false);
        }
      }
    }
  };

  return <div className="project-plan-panel">
    <section className="page-intro"><div><p className="kicker">计划预览</p><h2>看看这段学习怎样安排</h2><p>开始前可以调整；开始后保留当前计划与学习进度。</p></div>
      <button className="secondary-button" type="button" disabled={submitting || loading} onClick={() => void refresh()}>刷新状态</button>
    </section>
    {loading && <p role="status">正在读取当前项目计划…</p>}
    {error && <p className="form-error" role="alert">{error}。下面如有内容，为最近一次成功读取的结果。</p>}
    {paused && <p role="status">自动查询已暂停，后台仍可能继续生成。稍后点击刷新状态即可，无需再次生成。</p>}
    {message && <p role="status">{message}</p>}
    {data?.generation.message && <p className={generating ? "plan-preview-notice" : "workbench-caption"} role="status">{data.generation.message}</p>}
    {data && !locked && <section className="surface-card plan-generation-form">
      <h3>{data.preview ? "想调整一下学习安排？" : "准备第一份学习计划"}</h3>
      <p>单份资料解析完成后会尝试自动生成首份计划。当前仅支持一份不超过6000字符的Markdown，生成1–6项任务。</p>
      {ready.length ? <>
        <label>本次使用的资料<select value={materialId} disabled={submitting || generating} onChange={event => setMaterialId(event.target.value)}>
          {ready.map(item => <option key={item.material_id} value={item.material_id}>{item.name}</option>)}
        </select></label>
        {ready.length > 1 && <p className="workbench-caption">当前项目有多份资料，本次只使用你选中的这一份。</p>}
        <label>调整方向（可选）<textarea rows={3} maxLength={2000} value={direction} disabled={submitting || generating}
          onChange={event => setDirection(event.target.value)} placeholder="例如：先举例再解释，每项任务增加一个小练习" /></label>
        <button className="primary-button" type="button" disabled={submitting || generating || Boolean(error) || data.generation.status === "unavailable"} onClick={() => void generate()}>
          {submitting ? "正在提交…" : generating ? "正在生成…" : data.preview ? "按调整方向重新生成" : "生成学习计划"}
        </button>
      </> : <p>还没有已解析完成的资料，请在“学习项目”中添加资料或处理解析失败。</p>}
      <p className="workbench-caption">选中的资料与调整方向会发送给已配置的模型。生成失败保留原计划，成功后替换；已开始学习后不能整份重新生成。</p>
    </section>}
    {data?.preview && <PlanPreview key={`${data.preview.plan.id}:${data.preview.plan.updated_at}:${data.preview.plan.locked_at}`}
      token={token} projectId={projectId} planId={data.preview.plan.id} generating={generating || submitting || Boolean(error) || !["idle", "succeeded", "failed"].includes(data.generation.status)}
      onStarted={onStarted} />}
  </div>;
}