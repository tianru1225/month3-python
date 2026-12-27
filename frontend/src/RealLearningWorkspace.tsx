import { useCallback, useEffect, useRef, useState } from "react";
import { ArrowRight, ArrowUp, RefreshCw, Sparkles, Sprout, Square } from "lucide-react";
import { ApiRequestError, getJson, postJson, streamTaskQuestion } from "./api/client";
import type { Task, TaskAttempt } from "./api/client";
import { ChatContent } from "./LearningChat";
import { carryoverLabel } from "./learningTasks";
import TaskProgress from "./TaskProgress";
import "./answerChat.css";

type Message = { id: number; role: string; content: string; request_id: string | null; reply_to_id: number | null; evidence_id: number | null; status: "PENDING" | "COMPLETE" | "FAILED" | "STOPPED"; error_message: string | null; can_retry: boolean };
type Conversation = { task: Task; conversation_id: number | null; messages: Message[]; next_before_id: number | null; latest_evidence: { id: number; attempt_number: number; text_content: string } | null; latest_evaluation: { final_decision: string | null; model_result: Record<string, unknown> | null } | null };
type Mode = "question" | "answer";
type Outbox = { request_id: string; content: string; mode: Mode };
type Props = { token: string; scope: string; projectId: number; planId: number; view: string; today: string; tasks: Task[]; loading: boolean; error: string; onNavigate: (view: "overview" | "progress") => void; refreshKey: number; onRefresh: () => void };
const statusName = (value: string) => ({ DRAFT: "待开始", READY: "可开始", IN_PROGRESS: "进行中", SUBMITTED: "待评价", PASSED: "已通过", REVISION_REQUIRED: "待修订" }[value] || value);
const errorText = (error: unknown) => error instanceof Error ? error.message : "请求失败，请刷新核对。";
function readSelected(key: string): number | null {
  try { const value = Number(localStorage.getItem(key)); return Number.isSafeInteger(value) && value > 0 ? value : null; } catch { return null; }
}
function requestId(): string {
  // HTTP ECS previews may not expose crypto.randomUUID; getRandomValues is available there.
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64; bytes[8] = (bytes[8] & 63) | 128;
  const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

function Waiting({ grading = false }: { grading?: boolean }) {
  return <div className="answer-waiting" role="status"><span className="answer-sprout" aria-hidden="true"><Sprout size={27} /></span><span>{grading ? "正在核对你的答案" : "正在准备回答"}<span className="answer-dots" aria-hidden="true"><i /><i /><i /></span></span></div>;
}

export default function RealLearningWorkspace({ token, scope, projectId, planId, view, today, tasks, loading, error, onNavigate, refreshKey, onRefresh }: Props) {
  const base = `/projects/${projectId}/plans/${planId}`;
  const selectedKey = `learning.server-task.${scope}.${planId}`;
  const [taskId, setTaskId] = useState<number | null>(() => readSelected(selectedKey));
  const [pane, setPane] = useState<"tasks" | "chat">(taskId ? "chat" : "tasks");
  const [data, setData] = useState<Conversation | null>(null);
  const [draft, setDraft] = useState("");
  const [outbox, setOutbox] = useState<Outbox | null>(null);
  const [busy, setBusy] = useState(false);
  const [attempt, setAttempt] = useState<TaskAttempt | null>(null);
  const [partial, setPartial] = useState("");
  const [stopping, setStopping] = useState(false);
  const [mode, setMode] = useState<Mode>("question");
  const [operationKind, setOperationKind] = useState<"start" | "question" | "answer">("question");
  const [reading, setReading] = useState(false);
  const [notice, setNotice] = useState("");
  const lastRead = useRef<{ id: number; status: string } | null>(null);
  const rechecked = useRef("");
  const operation = useRef<AbortController | null>(null);
  const reads = useRef<AbortController | null>(null);
  const generation = useRef(0);
  const alive = useRef(true);
  const thread = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const nearBottom = useRef(true);
  const outboxKey = taskId ? `learning.unsent-question.${scope}.${planId}.${taskId}` : "";

  useEffect(() => { alive.current = true; return () => { alive.current = false; operation.current?.abort(); reads.current?.abort(); }; }, []);
  const apply = useCallback((value: Conversation) => {
    lastRead.current = { id: value.task.id, status: value.task.status };
    setData(value);
    // Only remove the transport draft once the server confirms this request ID.
    try {
      const raw = sessionStorage.getItem(outboxKey);
      if (raw && value.messages.some((m) => m.request_id === (JSON.parse(raw) as Outbox).request_id)) {
        sessionStorage.removeItem(outboxKey); setOutbox(null);
      }
    } catch { /* Keep the visible transport warning for manual recovery. */ }
  }, [outboxKey]);
  const refreshConversation = useCallback(async (manual = false) => {
    if (!taskId || operation.current) return;
    const sequence = ++generation.current;
    reads.current?.abort();
    const controller = new AbortController(); reads.current = controller;
    const timer = window.setTimeout(() => controller.abort(), 15_000);
    setReading(true);
    try {
      const value = await getJson<Conversation>(`${base}/tasks/${taskId}/conversation`, token, controller.signal);
      if (alive.current && sequence === generation.current) {
        if (value.task.id !== taskId || value.task.plan_id !== planId) throw new Error("对话与当前任务不匹配。");
        const prior = lastRead.current;
        apply(value);
        setNotice("");
        if (manual || (prior?.id === taskId && prior.status !== value.task.status)) onRefresh();
      }
    } catch (err) { if (alive.current && sequence === generation.current) setNotice(errorText(err)); }
    finally {
      window.clearTimeout(timer);
      if (reads.current === controller) reads.current = null;
      if (alive.current && sequence === generation.current) setReading(false);
    }
  }, [taskId, planId, base, token, apply, onRefresh]);

  useEffect(() => {
    setData(null); setDraft(""); setNotice(""); setOutbox(null); setMode("question"); nearBottom.current = true;
    try {
      const raw = outboxKey && sessionStorage.getItem(outboxKey);
      if (raw) {
        const value = JSON.parse(raw) as Outbox;
        if (typeof value.request_id !== "string" || typeof value.content !== "string") throw new Error("invalid outbox");
        value.mode = value.mode === "answer" ? "answer" : "question";
        setOutbox(value); setMode(value.mode);
      }
    } catch { setNotice("无法读取待确认的问题，请核对服务器记录。不要连续重复发送。"); }
    void refreshConversation();
    return () => { generation.current++; reads.current?.abort(); };
  }, [outboxKey, refreshConversation]);

  const last = data?.messages.at(-1);
  // Poll only a known pending reply. Reads never start a task or call the model.
  useEffect(() => {
    if (!last || last.status !== "PENDING" || last.can_retry || busy) return;
    const timer = window.setInterval(() => { if (!reads.current) void refreshConversation(); }, 3000);
    return () => window.clearInterval(timer);
  }, [last?.id, last?.status, last?.can_retry, busy, refreshConversation]);
  useEffect(() => {
    const fresh = tasks.find((task) => task.id === taskId);
    if (!fresh || !data || data.task.id !== taskId) return;
    // Initial list and conversation reads can land on opposite sides of a grade.
    // Reconcile at most once per mismatch, even if a service keeps returning stale data.
    if (data.task.status !== fresh.status) {
      const pair = `${taskId}:${data.task.status}:${fresh.status}`;
      if (rechecked.current !== pair && !operation.current && !reads.current) {
        rechecked.current = pair;
        void refreshConversation(true);
      }
      return;
    }
    rechecked.current = "";
    setData((current) => current?.task.id === taskId ? { ...current, task: fresh } : current);
  }, [tasks, taskId, data?.task.id, data?.task.status, refreshConversation]);
  useEffect(() => { if (thread.current && nearBottom.current) thread.current.scrollTop = thread.current.scrollHeight; }, [taskId, last?.id, last?.status, busy, outbox, partial]);
  useEffect(() => { if (input.current) { input.current.style.height = "auto"; input.current.style.height = `${Math.min(input.current.scrollHeight, 180)}px`; } }, [draft, taskId, mode]);

  const select = (id: number) => {
    if (operation.current) return;
    if (id !== taskId) { generation.current++; reads.current?.abort(); setData(null); setDraft(""); setOutbox(null); }
    try { localStorage.setItem(selectedKey, String(id)); } catch { /* Pointer is optional; messages remain on server. */ }
    setTaskId(id); setPane("chat"); onNavigate("overview");
    if (id === taskId) void refreshConversation();
  };
  const stop = async () => {
    const controller = operation.current;
    if (!taskId || !controller || !attempt || stopping) return;
    setStopping(true);
    try {
      // Let the server mark this specific attempt before closing the browser connection.
      await postJson<void>(`${base}/tasks/${taskId}/messages/${attempt.reply_id}/stop`,
        { started_at: attempt.started_at }, token, AbortSignal.timeout(10_000));
      controller.abort();
    } catch {
      if (alive.current && operation.current === controller) {
        setStopping(false);
        setNotice("停止请求未确认，请重试或等待服务器返回结果。");
      }
    }
  };
  const mutate = async (path: string, body: unknown, kind: "start" | "question" | "answer" = "question") => {
    if (!taskId || operation.current) return;
    reads.current?.abort();
    const sequence = ++generation.current;
    const controller = new AbortController(); operation.current = controller;
    const timer = window.setTimeout(() => controller.abort(), 100_000);
    setBusy(true); setOperationKind(kind); setReading(false); setNotice("");
    const current = () => alive.current && generation.current === sequence;
    const url = `${base}/tasks/${taskId}/${path}`;
    let rejected = false;
    try {
      if (kind === "question") {
        await streamTaskQuestion(url, body, token, controller.signal,
          value => { if (current()) setAttempt(value); },
          text => { if (current()) setPartial(text); });
      } else {
        const value = await postJson<Conversation>(url, body, token, controller.signal);
        if (current()) { apply(value); if (kind === "answer") setMode("question"); onRefresh(); }
      }
    } catch (err) {
      rejected = err instanceof ApiRequestError && err.status < 500;
      if (current() && (kind !== "question" || rejected)) setNotice(errorText(err) + "。请先刷新对话核对。");
    } finally {
      window.clearTimeout(timer);
      if (kind === "question" && !rejected && current()) {
        setAttempt(null);
        try {
          // Only a server read can confirm the final state, including after a lost last event.
          const value = await getJson<Conversation>(`${base}/tasks/${taskId}/conversation`, token, AbortSignal.timeout(15_000));
          if (value.task.id !== taskId || value.task.plan_id !== planId) throw new Error("对话与当前任务不匹配。");
          if (current()) { apply(value); setNotice(""); }
        } catch {
          if (current()) setNotice("尚未确认回答状态，请刷新对话核对。");
        }
      }
      operation.current = null;
      if (alive.current) {
        setAttempt(null); setStopping(false); setPartial(""); setBusy(false);
      }
    }
  };
  const send = (content: string) => {
    if (!content.trim() || busy || outbox) return;
    try {
      const value = { request_id: requestId(), content: content.trim(), mode };
      if (value.content.length > (mode === "answer" ? 20000 : 8000)) { setNotice("内容超过当前模式的长度限制，请缩短后发送。"); return; }
      sessionStorage.setItem(outboxKey, JSON.stringify(value));
      nearBottom.current = true; setOutbox(value); setDraft("");
      void mutate(mode === "answer" ? "answers" : "messages", { request_id: value.request_id, content: value.content }, mode);
    } catch { setNotice("无法暂存发送编号，请允许此站点存储后再发送，以便中断后恢复。"); }
  };
  const earlier = async () => {
    if (!taskId || !data?.next_before_id || reading || busy) return;
    const sequence = generation.current;
    setReading(true);
    try {
      const value = await getJson<Conversation>(`${base}/tasks/${taskId}/conversation?before_id=${data.next_before_id}`, token, AbortSignal.timeout(15_000));
      if (alive.current && sequence === generation.current) setData((current) => current ? { ...current, next_before_id: value.next_before_id, messages: [...value.messages, ...current.messages] } : current);
    } catch (err) { if (alive.current && sequence === generation.current) setNotice(errorText(err)); }
    finally { if (alive.current && sequence === generation.current) setReading(false); }
  };
  const task = data?.task;
  const needsStart = !data?.conversation_id || (task && ["DRAFT", "READY"].includes(task.status));
  const streaming = busy && operationKind === "question";
  const canTalk = !!task && !needsStart && !reading && ["IN_PROGRESS", "SUBMITTED", "PASSED", "REVISION_REQUIRED"].includes(task.status) && (!last || last.status === "COMPLETE" || last.status === "STOPPED");
  const canAnswer = !!task && !needsStart && ["IN_PROGRESS", "REVISION_REQUIRED"].includes(task.status);
  const pendingGrade = last?.reply_to_id && data?.messages.some((item) => item.id === last.reply_to_id && item.evidence_id != null);
  const changeMode = (next: Mode) => { setMode(next); input.current?.focus(); };
  const pending = tasks.filter((task) => task.status !== "PASSED");
  const rows = (items: Task[]) => items.map((item) => {
    const reason = carryoverLabel(item, today);
    return <button className={`task-row${item.id === taskId ? " is-selected" : ""}`} key={item.id} type="button" disabled={busy} onClick={() => select(item.id)}>
      <span>
        <strong>{item.title}</strong>
        <small data-state={item.status}>{!item.prerequisites_complete && item.status !== "PASSED" ? "前置未完成" : statusName(item.status)}
          {reason && item.scheduled_date && <span title={reason}> · 顺延自 {item.scheduled_date.slice(0, 4) === today.slice(0, 4) ? item.scheduled_date.slice(5).replace("-", "/") : item.scheduled_date}</span>}
        </small>
      </span>
      <ArrowRight size={16} />
    </button>;
  });

  return <>
    <div className="real-today" hidden={view !== "overview"}>
      <div className="learning-mobile-tabs">{(["tasks", "chat"] as const).map(key =>
        <button key={key} type="button" aria-pressed={pane === key} className={pane === key ? "active" : ""} onClick={() => setPane(key)}>{key === "tasks" ? "今日任务" : "学习对话"}</button>
      )}</div>
      <div className={`today-learning-layout mobile-${pane}`}>
        <section className="surface-card learning-chat answer-chat">
          <div className="card-heading"><h3>{task ? task.title : "请选择学习任务"} {task && <span className="status-pill" data-state={task.status}>{needsStart && !task.prerequisites_complete ? "前置未完成" : statusName(task.status)}</span>}</h3><button className="text-button" type="button" disabled={!taskId || busy || reading} onClick={() => void refreshConversation(true)}><RefreshCw size={15} />刷新对话</button></div>
          {task && <div className="evidence-task-summary">
            <div>交付内容：{task.deliverable}</div>
            <details key={task.id} className="task-requirements">
              <summary>任务详情与验收标准</summary>
              <p>任务 #{task.id} · {task.objective}</p>
              <p>原排期：{task.scheduled_date || "未排期"} · 预计 {task.estimated_minutes} 分钟</p>
              <p>{task.instructions}</p>
              <ol>{task.steps.map((step, i) => <li key={i}>{step}</li>)}</ol>
              <strong>验收标准</strong>
              <ul>{task.acceptance_criteria.map((item, i) => <li key={i}>{item}</li>)}</ul>
              {task.prerequisites.length > 0 && <p>前置任务：{task.prerequisites.map((p) => `#${p.task_id} ${statusName(p.status)}`).join("、")}</p>}
            </details>
          </div>}
          {reading && <p role="status">正在读取服务器记录…</p>}
          {notice && <p className="form-error" role="alert">{notice}</p>}
          <div className="learning-chat-thread learning-chat-messages answer-thread" ref={thread} aria-label="任务对话" onScroll={() => { const element = thread.current; if (element) nearBottom.current = element.scrollHeight - element.scrollTop - element.clientHeight < 90; }}>
            {data?.next_before_id && <button className="text-button" type="button" disabled={reading || busy} onClick={() => void earlier()}>查看更早消息</button>}
          {data?.messages.map((message) => streaming && !outbox && message.can_retry ? null : <article className={`learning-message ${message.role}`} key={message.id}>
              <div className="learning-message-main"><small>{message.role === "user" ? "你" : "学习助手"}{message.evidence_id && <span className="answer-badge">正式答案 · #{message.evidence_id}</span>}</small>{message.role === "user" ? <p className="user-message-text">{message.content}</p> : <div className="assistant-message-content"><ChatContent content={message.content} /></div>}
                {message.status === "PENDING" && (message.can_retry ? <p role="status">等待已超时，内容已保存，可以重试本条。</p> : <Waiting grading={!!pendingGrade} />)}
                {message.status === "STOPPED" && <p className="workbench-caption">已停止生成</p>}
                {message.error_message && <p className="form-error">{message.error_message}</p>}
                {message.can_retry && <button className="secondary-button" type="button" disabled={busy || reading} onClick={() => void mutate(`messages/${message.id}/retry`, {}, pendingGrade ? "answer" : "question")}>{pendingGrade ? "继续批改此答案" : "重试这条回答"}</button>}
              </div>
            </article>)}
            {outbox && !data?.messages.some((item) => item.request_id === outbox.request_id) && <article className="learning-message user answer-optimistic"><div className="learning-message-main"><small>你{outbox.mode === "answer" && <span className="answer-badge">正式答案</span>}{!attempt && !partial && (busy ? " · 发送中" : " · 待确认")}</small><p className="user-message-text">{outbox.content}</p></div></article>}
            {streaming && <article className="learning-message assistant">
              {partial ? <div className="learning-message-main"><small>学习助手 · 生成中</small>
                <div className="assistant-message-content"><ChatContent content={partial} /></div>
              </div> : <Waiting />}
            </article>}
            {busy && operationKind === "answer" && last?.status !== "PENDING" && <article className="learning-message assistant"><Waiting grading /></article>}
            {task && !data?.messages.length && !outbox && <p className="chat-welcome-description">开始任务后，可以请导师从第一步讲解，也可以提出你遇到的问题。</p>}
          </div>
          {task && needsStart && <button className="primary-button" type="button" disabled={busy || reading || !task.prerequisites_complete} onClick={() => void mutate("start", {}, "start")}>{busy ? "正在开始…" : "开始这个任务"}</button>}
          {task && !task.prerequisites_complete && <p className="workbench-caption">先完成前置任务：{task.prerequisites.filter((item) => item.status !== "PASSED").map((item) => `#${item.task_id}`).join("、")}</p>}
          {outbox && !busy && <div className="answer-recovery" role="status"><span>上次发送结果尚未确认，请先刷新；继续确认不会重复提交。</span><button type="button" className="text-button" disabled={reading} onClick={() => void mutate(outbox.mode === "answer" ? "answers" : "messages", { request_id: outbox.request_id, content: outbox.content }, outbox.mode)}>继续确认</button></div>}
          {data?.latest_evaluation?.final_decision && !data.latest_evaluation.model_result && <p className="workbench-caption">此任务含历史格式验收结果，未经过知识批改，不计作已掌握。请用新任务体验模型批改。</p>}
          {!data?.messages.length && canTalk && !outbox && mode === "question" && <button className="text-button" type="button" disabled={busy} onClick={() => send("请从这个任务的第一步开始讲解，给出例子和一个小练习。") }><Sparkles size={16} />从第一步引导我</button>}
          {task && !needsStart && <form className={`answer-composer ${mode === "answer" ? "is-answer" : ""}`} onSubmit={(event) => { event.preventDefault(); if (canTalk && (mode !== "answer" || canAnswer)) send(draft); }}>
            <div className="answer-mode" role="group" aria-label="输入用途"><button type="button" aria-pressed={mode === "question"} disabled={busy || !!outbox} onClick={() => changeMode("question")}>提问</button><button type="button" aria-pressed={mode === "answer"} disabled={!canAnswer || busy || !!outbox} onClick={() => changeMode("answer")}>提交答案</button></div>
            <textarea ref={input} rows={2} maxLength={mode === "answer" ? 20000 : 8000} value={draft} disabled={!task || needsStart || !!outbox} onChange={(event) => setDraft(event.target.value)} placeholder={mode === "answer" ? "写下正式答案，可以包含代码、解释和运行结果…" : "提问，或说说你想怎么学…"} aria-label={mode === "answer" ? "正式答案" : "任务问题"} onKeyDown={(event) => { if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing && mode === "question") { event.preventDefault(); if (canTalk) send(draft); } }} />
            <div className="answer-composer-bottom">
              <small>{streaming ? (stopping ? "正在停止…" : attempt ? "正在生成回答" : partial ? "正在核对记录…" : "正在连接…") : mode === "answer" ? "正式批改，不运行代码 · 回车换行" : "Enter 发送 · Shift+Enter 换行"}</small>
              {streaming ? <button type="button" className="answer-send" aria-label="停止生成" title="停止生成" onClick={() => void stop()} disabled={!attempt || stopping}><Square size={14} fill="currentColor" /></button>
                : <button className="answer-send" type="submit" disabled={!canTalk || busy || !!outbox || !draft.trim() || (mode === "answer" && !canAnswer)} aria-label={mode === "answer" ? "提交答案并批改" : "发送问题"}>{mode === "answer" && <span>提交并批改</span>}<ArrowUp size={19} /></button>}
            </div>
          </form>}

        </section>
        <aside className="surface-card today-workbench">
          <div className="card-heading"><h3>今日任务</h3><small>{today} · 北京时间</small></div>
          {!loading && !error && <p className="workbench-caption">待完成 {pending.length} 项</p>}
          {loading ? <p role="status">正在加载任务…</p> : error ? <p className="form-error">{error}</p> : <><div className="task-preview-list">{rows(pending)}</div>{!pending.length && <p>今天暂无待办，可到学习进度查看记录。</p>}<details className="completed-tasks"><summary>今日已完成 · {tasks.length - pending.length}</summary>{rows(tasks.filter((item) => item.status === "PASSED"))}</details></>}
          <button className="workbench-history-link" type="button" disabled={busy} onClick={() => onNavigate("progress")}>查看全部任务<ArrowRight size={15} /></button>
        </aside>
      </div>
    </div>
    {view === "progress" && <TaskProgress token={token} projectId={projectId} planId={planId}
      refreshKey={refreshKey} busy={busy} onSelect={select} statusName={statusName} />}
  </>;
}
