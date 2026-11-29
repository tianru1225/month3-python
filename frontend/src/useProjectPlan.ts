import { useCallback, useEffect, useRef, useState } from "react";
import { getJson } from "./api/client";

export type ProjectPlanState = {
  project_id: number;
  preview: null | {
    plan: { id: number; project_id: number; locked_at: string | null; updated_at: string; content: Record<string, unknown> };
    adjustment_direction: string;
    can_start: boolean;
    tasks: { id: number; title: string }[];
  };
  materials: { material_id: number; name: string; parse_status: string }[];
  generation: { status: string; job_id: string | null; message: string };
};

export function generationActive(status?: string): boolean {
  return ["queued", "started", "deferred", "scheduled"].includes(status || "");
}

export function useProjectPlan(token: string, projectId: number | null) {
  const [data, setData] = useState<ProjectPlanState | null>(null);
  const [dataToken, setDataToken] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [paused, setPaused] = useState(false);
  const request = useRef<AbortController | null>(null);
  const timer = useRef<number | undefined>(undefined);
  const polls = useRef(0);
  const scope = useRef({ token, projectId });
  scope.current = { token, projectId };

  const load = useCallback(async function query(reset = false): Promise<void> {
    if (!projectId || scope.current.projectId !== projectId || scope.current.token !== token) return;
    window.clearTimeout(timer.current);
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    if (reset) { polls.current = 0; setPaused(false); }
    const timeout = window.setTimeout(() => controller.abort(), 15_000);
    const valid = () => request.current === controller && scope.current.projectId === projectId && scope.current.token === token;
    try {
      const next = await getJson<ProjectPlanState>(`/projects/${projectId}/plan`, token, controller.signal);
      if (!valid()) return;
      if (next.project_id !== projectId || (next.preview && next.preview.plan.project_id !== projectId)) throw new Error("项目计划响应不匹配，请刷新。");
      setData(next);
      setDataToken(token);
      setError("");
      polls.current += 1;
      const active = generationActive(next.generation.status) || next.materials.some(item => ["QUEUED", "PARSING"].includes(item.parse_status));
      if (active && polls.current < 120) timer.current = window.setTimeout(() => void query(), 3000);
      else setPaused(active);
    } catch (reason) {
      if (valid()) setError(controller.signal.aborted ? "计划查询超时，请刷新核对。" : reason instanceof Error ? reason.message : "计划查询失败，请重试。");
    } finally {
      window.clearTimeout(timeout);
      if (valid()) { request.current = null; setLoading(false); }
    }
  }, [token, projectId]);

  useEffect(() => {
    setData(null);
    setError("");
    setLoading(Boolean(projectId));
    setPaused(false);
    if (projectId) void load(true);
    const focus = () => { if (!document.hidden && projectId) void load(true); };
    window.addEventListener("focus", focus);
    document.addEventListener("visibilitychange", focus);
    return () => {
      window.clearTimeout(timer.current);
      request.current?.abort();
      request.current = null;
      window.removeEventListener("focus", focus);
      document.removeEventListener("visibilitychange", focus);
    };
  }, [load, projectId]);

  return {
    data: data?.project_id === projectId && dataToken === token ? data : null,
    error, loading, paused,
    refresh: useCallback(() => load(true), [load]),
  };
}