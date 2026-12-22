import { useCallback, useEffect, useRef, useState } from "react";
import { ChevronRight, Search, X } from "lucide-react";
import { getJson } from "./api/client";
import { acceptPage, progressPercent, progressQuery } from "./progressQuery";
import type { ProgressPage } from "./progressQuery";
import "./taskProgress.css";

const filters = [["", "全部"], ["IN_PROGRESS", "进行中"], ["REVISION_REQUIRED", "待修订"], ["PASSED", "已通过"]];

type Props = {
  token: string;
  projectId: number;
  planId: number;
  refreshKey: number;
  busy: boolean;
  onSelect: (id: number) => void;
  statusName: (status: string) => string;
};

export default function TaskProgress({ token, projectId, planId, refreshKey, busy, onSelect, statusName }: Props) {
  const [input, setInput] = useState("");
  const [filter, setFilter] = useState({ text: "", status: "" });
  const [page, setPage] = useState<ProgressPage | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const request = useRef<AbortController | null>(null);

  const load = useCallback(async (previous: ProgressPage | null = null) => {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    const timer = window.setTimeout(() => controller.abort(), 15_000);
    const after = previous?.next_after_position ?? 0;
    setLoading(true);
    setError("");
    if (!previous) setPage(null);
    try {
      const query = progressQuery(filter.text, filter.status, after);
      const path = `/projects/${projectId}/plans/${planId}/tasks`;
      const next = await getJson<ProgressPage>(query ? path + "?" + query : path, token, controller.signal);
      if (request.current === controller) setPage(acceptPage(previous, next, projectId, planId, after));
    } catch (err) {
      if (request.current === controller) {
        setError(controller.signal.aborted ? "查询超时，请重试。" : err instanceof Error ? err.message : "任务查询失败。");
      }
    } finally {
      window.clearTimeout(timer);
      if (request.current === controller) {
        request.current = null;
        setLoading(false);
      }
    }
  }, [projectId, planId, token, filter]);

  useEffect(() => {
    void load();
    return () => { request.current?.abort(); request.current = null; };
  }, [load, refreshKey]);

  const percent = page && progressPercent(page.passed, page.total);
  const search = (text: string, status = filter.status) => setFilter({ text: text.trim(), status });
  return <section className="surface-card task-progress" aria-label="任务与记录">
    <header>
      <h2>任务与记录</h2>
      {page && <span>已通过 {page.passed} / {page.total} 项 <strong>{percent}%</strong></span>}
    </header>
    <progress aria-label="计划完成进度" max={page?.total || 1} value={page?.passed ?? 0} />
    <form role="search" onSubmit={(event) => { event.preventDefault(); search(input); }}>
      <div className="tp-search">
        <Search size={17} aria-hidden="true" />
        <input aria-label="任务名称或 ID" maxLength={160} placeholder="搜索任务名称或 ID" value={input}
          onChange={(event) => { setInput(event.target.value); if (!event.target.value) search(""); }} />
        {input && <button type="button" aria-label="清空搜索" onClick={() => { setInput(""); search(""); }}><X size={16} /></button>}
      </div>
      <button type="submit" className="primary-button">搜索</button>
    </form>
    <div className="tp-filters" role="group" aria-label="按任务状态筛选">
      {filters.map(([value, label]) => <button key={value} type="button" aria-pressed={filter.status === value}
        onClick={() => search(input, value)}>{label}</button>)}
    </div>
    <div aria-busy={loading}>
      {page?.items.map((item) => <button type="button" className="tp-row" key={item.id} disabled={busy}
        onClick={() => onSelect(item.id)}>
        <span>{item.title}</span>
        <small data-state={item.prerequisites_complete ? item.status : "BLOCKED"}>
          {item.prerequisites_complete ? statusName(item.status) : "前置未完成"}
        </small>
        <ChevronRight size={16} aria-hidden="true" />
      </button>)}
    </div>
    {loading && <p role="status">正在读取任务…</p>}
    {error && <p role="alert" className="form-error">{error} <button className="text-button" type="button" onClick={() => void load(page)}>重试</button></p>}
    {!loading && !error && page && !page.items.length && <p role="status">
      {page.total ? "没有符合条件的任务。" : "当前计划还没有任务。"}
      {(filter.text || filter.status) && <button type="button" className="text-button" onClick={() => { setInput(""); search("", ""); }}>查看全部</button>}
    </p>}
    {!loading && !error && page?.next_after_position != null &&
      <button className="text-button tp-more" type="button" onClick={() => void load(page)}>加载更多</button>}
  </section>;
}
