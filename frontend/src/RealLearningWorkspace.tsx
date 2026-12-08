import { useCallback, useEffect, useRef, useState } from "react";
import { ArrowRight, ArrowUp, RefreshCw, Sparkles } from "lucide-react";
import { getJson, postJson } from "./api/client";
import type { Task } from "./api/client";
import { ChatContent } from "./LearningChat";

type Message = { id: number; role: string; content: string; request_id: string | null; reply_to_id: number | null; status: "PENDING" | "COMPLETE" | "FAILED"; error_message: string | null; can_retry: boolean };
type Conversation = { task: Task; conversation_id: number | null; messages: Message[]; next_before_id: number | null };
type HistoryItem = { conversation_id: number; task_id: number; title: string; status: string; created_at: string };
type History = { items: HistoryItem[]; next_before_id: number | null };
type Outbox = { request_id: string; content: string };
type Props = { token: string; scope: string; projectId: number; planId: number; view: string; today: string; tasks: Task[]; loading: boolean; error: string; onNavigate: (view: "overview" | "progress" | "plan") => void; onExample: () => void; onEvidence: (task: Task) => void; onRefresh: () => void };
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

export default function RealLearningWorkspace({ token, scope, projectId, planId, view, today, tasks, loading, error, onNavigate, onExample, onEvidence, onRefresh }: Props) {
  const base = `/projects/${projectId}/plans/${planId}`;
  const selectedKey = `learning.server-task.${scope}.${planId}`;
  const [taskId, setTaskId] = useState<number | null>(() => readSelected(selectedKey));
  const [pane, setPane] = useState<"tasks" | "chat">(taskId ? "chat" : "tasks");
  const [data, setData] = useState<Conversation | null>(null);
  const [draft, setDraft] = useState("");
  const [outbox, setOutbox] = useState<Outbox | null>(null);
  const [busy, setBusy] = useState(false);
  const [reading, setReading] = useState(false);
  const [notice, setNotice] = useState("");
  const [query, setQuery] = useState("");
  const [history, setHistory] = useState<History>({ items: [], next_before_id: null });
  const [historyError, setHistoryError] = useState("");
  const [historyBusy, setHistoryBusy] = useState(false);
  const operation = useRef<AbortController | null>(null);
  const reads = useRef<AbortController | null>(null);
  const generation = useRef(0);
  const alive = useRef(true);
  const thread = useRef<HTMLDivElement>(null);
  const outboxKey = taskId ? `learning.unsent-question.${scope}.${planId}.${taskId}` : "";

  useEffect(() => { alive.current = true; return () => { alive.current = false; operation.current?.abort(); reads.current?.abort(); }; }, []);
  const apply = useCallback((value: Conversation) => {
    setData(value);
    // Only remove the transport draft once the server confirms this request ID.
    try {
      const raw = sessionStorage.getItem(outboxKey);
      if (raw && value.messages.some((m) => m.request_id === (JSON.parse(raw) as Outbox).request_id)) {
        sessionStorage.removeItem(outboxKey); setOutbox(null);
      }
    } catch { /* Keep the visible transport warning for manual recovery. */ }
  }, [outboxKey]);
  const refreshConversation = useCallback(async () => {
    if (!taskId || operation.current) return;
    const sequence = ++generation.current;
    reads.current?.abort();
    const controller = new AbortController(); reads.current = controller;
    const timer = window.setTimeout(() => controller.abort(), 15_000);
    setReading(true);
    try {
      const value = await getJson<Conversation>(`${base}/tasks/${taskId}/conversation`, token, controller.signal);
      if (alive.current && sequence === generation.current) { apply(value); setNotice(""); }
    } catch (err) { if (alive.current && sequence === generation.current) setNotice(errorText(err)); }
    finally { window.clearTimeout(timer); if (alive.current && sequence === generation.current) setReading(false); }
  }, [taskId, base, token, apply]);

  useEffect(() => {
    setData(null); setDraft(""); setNotice(""); setOutbox(null);
    try {
      const raw = outboxKey && sessionStorage.getItem(outboxKey);
      if (raw) {
        const value = JSON.parse(raw) as Outbox;
        if (typeof value.request_id !== "string" || typeof value.content !== "string") throw new Error("invalid outbox");
        setOutbox(value);
      }
    } catch { setNotice("无法读取待确认的问题，请核对服务器记录。不要连续重复发送。"); }
    void refreshConversation();
    return () => { generation.current++; reads.current?.abort(); };
  }, [outboxKey, refreshConversation]);

  const last = data?.messages.at(-1);
  // Poll only a known pending reply. Reads never start a task or call the model.
  useEffect(() => {
    if (!last || last.status !== "PENDING" || last.can_retry || busy) return;
    const timer = window.setInterval(() => void refreshConversation(), 3000);
    return () => window.clearInterval(timer);
  }, [last?.id, last?.status, last?.can_retry, busy, refreshConversation]);
  useEffect(() => {
    const fresh = tasks.find((task) => task.id === taskId);
    if (fresh) setData((current) => current ? { ...current, task: fresh } : current);
  }, [tasks, taskId]);
  useEffect(() => { if (thread.current) thread.current.scrollTop = thread.current.scrollHeight; }, [taskId, last?.id, last?.status]);

  const loadHistory = useCallback(async (before?: number) => {
    setHistoryBusy(true);
    try {
      const value = await getJson<History>(`${base}/task-conversations${before ? `?before_id=${before}` : ""}`, token, AbortSignal.timeout(15_000));
      if (alive.current) { setHistory((old) => ({ ...value, items: before ? [...old.items, ...value.items] : value.items })); setHistoryError(""); }
    } catch (err) { if (alive.current) setHistoryError(errorText(err)); }
    finally { if (alive.current) setHistoryBusy(false); }
  }, [base, token]);
  useEffect(() => { if (view === "progress") void loadHistory(); }, [view, loadHistory]);

  const select = (id: number) => {
    if (operation.current) return;
    if (id !== taskId) { generation.current++; reads.current?.abort(); setData(null); setDraft(""); setOutbox(null); }
    try { localStorage.setItem(selectedKey, String(id)); } catch { /* Pointer is optional; messages remain on server. */ }
    setTaskId(id); setPane("chat"); onNavigate("overview");
    if (id === taskId) void refreshConversation();
  };
  const mutate = async (path: string, body: unknown) => {
    if (!taskId || operation.current) return;
    reads.current?.abort(); generation.current++;
    const controller = new AbortController(); operation.current = controller;
    const timer = window.setTimeout(() => controller.abort(), 100_000);
    setBusy(true); setReading(false); setNotice("");
    try {
      const value = await postJson<Conversation>(`${base}/tasks/${taskId}/${path}`, body, token, controller.signal);
      if (alive.current) { apply(value); onRefresh(); }
    } catch (err) { if (alive.current) setNotice(errorText(err) + "。结果可能已保存，请刷新对话核对；待确认的问题可使用原发送编号继续确认。"); }
    finally { window.clearTimeout(timer); operation.current = null; if (alive.current) setBusy(false); }
  };
  const send = (content: string) => {
    if (!content.trim() || busy || outbox) return;
    try {
      const value = { request_id: requestId(), content: content.trim() };
      sessionStorage.setItem(outboxKey, JSON.stringify(value));
      setOutbox(value); setDraft(""); void mutate("messages", value);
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
  const needsStart = !data?.conversation_id || (task && ["DRAFT", "READY", "REVISION_REQUIRED"].includes(task.status));
  const canTalk = !!task && !needsStart && ["IN_PROGRESS", "SUBMITTED", "PASSED"].includes(task.status) && (!last || last.status === "COMPLETE");
  const pending = tasks.filter((task) => task.status !== "PASSED");
  const rows = (items: Task[]) => items.map((item) => <button className={`task-row${item.id === taskId ? " is-selected" : ""}`} key={item.id} type="button" disabled={busy} onClick={() => select(item.id)}><span className="task-row-number">{item.position}</span><span><strong>{item.title}</strong><small>#{item.id} · {statusName(item.status)}{!item.prerequisites_complete ? " · 前置任务未完成" : ""}</small></span><ArrowRight size={16} /></button>);

  return <>
    <div hidden={view !== "overview"}>
      <div className="learning-mobile-tabs"><button type="button" onClick={() => setPane("tasks")}>今日任务</button><button type="button" onClick={() => setPane("chat")}>学习对话</button></div>
      <div className={`today-learning-layout mobile-${pane}`}>
        <section className="surface-card learning-chat" style={{ height: "auto", minHeight: 560, gap: 12 }}>
          <div className="card-heading"><div><p className="kicker">任务学习</p><h3>{task ? `#${task.id} ${task.title}` : "选择右侧任务"}</h3></div><button className="text-button" type="button" disabled={!taskId || busy || reading} onClick={() => void refreshConversation()}><RefreshCw size={15} />刷新对话</button></div>
          {task && <div className="evidence-task-summary"><span className="status-pill">{statusName(task.status)}</span><p>{task.objective}</p><small>交付内容：{task.deliverable}</small></div>}
          {reading && <p role="status">正在读取服务器记录…</p>}
          {notice && <p className="form-error" role="alert">{notice}</p>}
          <div className="learning-chat-thread learning-chat-messages" ref={thread} aria-label="服务端任务对话" style={{ minHeight: 220, maxHeight: "55vh", width: "100%", overflowY: "auto" }}>
            {data?.next_before_id && <button className="text-button" type="button" disabled={reading || busy} onClick={() => void earlier()}>查看更早消息</button>}
            {data?.messages.map((message) => <article className={`learning-message ${message.role}`} key={message.id}>
              <div className="learning-message-main"><small>{message.role === "user" ? "你" : "学习助手"}</small>{message.role === "user" ? <p className="user-message-text">{message.content}</p> : <div className="assistant-message-content"><ChatContent content={message.content} /></div>}
                {message.status === "PENDING" && <p role="status">{message.can_retry ? "回答等待已超时，可以重试本条。" : "正在生成回答…问题已保存。"}</p>}
                {message.error_message && <p className="form-error">{message.error_message}</p>}
                {message.can_retry && <button className="secondary-button" type="button" disabled={busy} onClick={() => void mutate(`messages/${message.id}/retry`, {})}>重试这条回答</button>}
              </div>
            </article>)}
            {task && !data?.messages.length && <p className="chat-welcome-description">开始任务后，可以请导师从第一步讲解，也可以提出你遇到的问题。</p>}
          </div>
          {task && needsStart && <button className="primary-button" type="button" disabled={busy || reading || !task.prerequisites_complete} onClick={() => void mutate("start", {})}>{task.status === "REVISION_REQUIRED" ? "继续修订" : "开始这个任务"}</button>}
          {task && !task.prerequisites_complete && <p className="workbench-caption">先完成前置任务：{task.prerequisites.filter((item) => item.status !== "PASSED").map((item) => `#${item.task_id}`).join("、")}</p>}
          {outbox && <div className="upload-result"><p>这条问题尚待服务器确认：{outbox.content}</p><button type="button" className="secondary-button" disabled={busy || reading} onClick={() => void mutate("messages", outbox)}>继续确认原消息</button></div>}
          {canTalk && !outbox && <>
            {!data?.messages.length && <button className="secondary-button" type="button" disabled={busy} onClick={() => send("请从这个任务的第一步开始，一次讲一个知识点，并给我一个小练习。") }><Sparkles size={16} />从第一步引导我</button>}
            <form className="learning-composer" onSubmit={(event) => { event.preventDefault(); send(draft); }}>
              <textarea rows={3} maxLength={8000} value={draft} disabled={busy} onChange={(event) => setDraft(event.target.value)} placeholder="提问或描述你的尝试；正式答案请用提交成果。" aria-label="任务问题" onKeyDown={(event) => { if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); send(draft); } }} />
              <button className="chat-send-button" type="submit" disabled={busy || !draft.trim()} aria-label="发送问题"><ArrowUp size={20} /></button>
            </form>
          </>}
          {task && ["IN_PROGRESS", "SUBMITTED"].includes(task.status) && <button className="secondary-button" type="button" disabled={busy || reading} onClick={() => onEvidence(task)}>{task.status === "SUBMITTED" ? "继续成果评价" : "提交成果"}</button>}
          <p className="chat-footnote">任务对话保存到服务器；当前一次显示完整回答。导师读取任务目标与步骤，尚未检索原始资料。普通提问不提交成果、不判定任务通过。</p>
        </section>
        <aside className="surface-card today-workbench"><div className="card-heading"><div><p className="kicker">今日工作台</p><h3>选择任务，逐步学习</h3></div></div><p className="workbench-caption">{today} · {pending.length} 项待完成</p><p className="workbench-caption">点击卡片查看对话，首次点击“开始这个任务”后正式开始；切回已有任务继续原对话。历史未完成任务尚未自动顺延。</p>
          {loading ? <p role="status">正在加载任务…</p> : error ? <p className="form-error">{error}</p> : <><div className="task-preview-list">{rows(pending)}</div>{!pending.length && <p>今天暂无待办，可到学习进度查看记录。</p>}<details className="completed-tasks"><summary>今日已完成</summary>{rows(tasks.filter((item) => item.status === "PASSED"))}</details></>}
          <button className="workbench-history-link" type="button" disabled={busy} onClick={() => onNavigate("progress")}>任务与对话记录<ArrowRight size={15} /></button>
        </aside>
      </div>
    </div>
    {view === "progress" && <section className="learning-progress"><div className="page-intro"><h2>任务与对话记录</h2><p>每个任务保留一段服务端对话；切换任务不会覆盖其他任务记录。</p></div>
      <form className="task-history-tools" onSubmit={(event) => { event.preventDefault(); const id = Number(query.replace(/^#/, "").trim()); if (Number.isSafeInteger(id) && id > 0) select(id); else setHistoryError("请输入当前计划内的数字任务 ID。"); }}><label>按任务 ID 查看<input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="例如 123" /></label><button className="secondary-button" disabled={busy} type="submit">查询对话</button></form>
      {historyError && <p className="form-error">{historyError}</p>}
      {history.items.map((item) => <article className="surface-card task-history-card" key={item.conversation_id}><div><small>#{item.task_id} · {statusName(item.status)}</small><h3>{item.title}</h3><p>对话创建于 {new Date(item.created_at).toLocaleString("zh-CN")}</p></div><button className="secondary-button" type="button" disabled={busy} onClick={() => select(item.task_id)}>查看对话</button></article>)}
      {history.next_before_id && <button className="secondary-button" type="button" disabled={historyBusy} onClick={() => void loadHistory(history.next_before_id!)}>加载更早记录</button>}
      {!historyBusy && !history.items.length && <p>尚无服务端任务对话。旧版本本机演示记录不会自动上传。</p>}
      <p className="workbench-caption">当前仅提供已开始对话的任务列表和任务ID精确查询；全量任务名称搜索及真实知识复习后续接入。</p>
      <button className="text-button" type="button" disabled={busy} onClick={onExample}>体验Python学习与复习示例</button><button className="text-button" type="button" disabled={busy} onClick={() => onNavigate("plan")}>查看计划预览</button>
    </section>}
  </>;
}
