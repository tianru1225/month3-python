import { getStoredAccessToken } from "./api/client";
import PlanPreview from "./PlanPreview";

function positiveId(value: string | null): number | null {
  if (!value || !/^[1-9]\d*$/.test(value)) return null;
  const id = Number(value);
  return Number.isSafeInteger(id) ? id : null;
}

export default function PlanPreviewPage() {
  const params = new URLSearchParams(window.location.search);
  const projectId = positiveId(params.get("project_id"));
  const planId = positiveId(params.get("plan_id"));
  let token: string | null = null;
  try { token = getStoredAccessToken(); } catch { /* Render the login link. */ }
  return <main className="plan-preview-page">
    <nav aria-label="返回"><a href="/app?view=progress">返回学习工作台</a><a href="/login">登录</a></nav>
    {!token ? <p role="alert">请先登录，再在同一浏览器标签页打开计划预览链接。</p>
      : !projectId || !planId ? <p role="alert">计划链接不完整，请使用对应项目的预览链接。</p>
      : <PlanPreview key={`${projectId}:${planId}`} token={token} projectId={projectId} planId={planId} />}
  </main>;
}