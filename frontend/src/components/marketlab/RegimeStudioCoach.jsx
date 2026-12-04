import { useEffect, useRef, useState } from "react";
import { streamRegimeCoach } from "../../services/api.js";
import { fmtInt, fmtNum } from "../../services/format.js";
import Markdown from "../Markdown.jsx";

/**
 * Regime Studio Part 4 — the AI coach beside the chart (Claude Opus 5.5).
 * It scores settings on the TUNE period only (the backend cuts the data at the
 * check date before any tool runs), checks neighbours for a plateau, runs the
 * coin-flip test and the scorecard, and suggests settings as Apply cards.
 * Applying only moves the sliders. Backend: services/regime_coach.py, rules in
 * backend/skills/regime-coach/.
 *
 * The chat survives switching Market Lab tabs (module memory), not a page reload.
 */
const memory = { items: null, messages: [], tried: [] };

const WELCOME =
  "Hi! I'm your tuning coach. I can try detector settings for you, but **only on the Tune " +
  "period**. I can't see the check period or the holdout, and that's on purpose.\n\n" +
  "What I can do:\n" +
  "- score a setting (how well the colors match your answer key, and what trading them makes vs holding the coin)\n" +
  "- sweep one slider to find a **plateau** (nearby values score about the same) instead of a lucky spike\n" +
  "- run the coin-flip test and the scorecard across coins\n" +
  "- suggest a setting as an **Apply** card. Applying only moves your sliders.\n\n" +
  "I count every setting we try. The more we try, the more skeptical we should be of the best one.";

const STARTERS = [
  "Is this detector any good on this coin? Score it and run the coin-flip test.",
  "Find a steadier setting for this detector: a plateau, not a spike.",
  "Run the scorecard for these settings on BTC, ETH, BNB, LTC and RENDER, 1h and 4h.",
  "Which of the three detectors suits this coin best, and why?",
];

export default function RegimeStudioCoach({ context, catalog, onApply, onClose }) {
  const [items, setItems] = useState(() => memory.items || [{ id: 0, role: "assistant", text: WELCOME }]);
  const [tried, setTried] = useState(() => memory.tried);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const apiMessages = useRef(memory.messages);
  const idc = useRef(items.reduce((m, x) => Math.max(m, x.id), 0) + 1);
  const assistantId = useRef(null);
  const scrollRef = useRef(null);
  const ctrl = useRef(null);

  useEffect(() => { memory.items = items; }, [items]);
  useEffect(() => { memory.tried = tried; }, [tried]);
  useEffect(() => () => ctrl.current?.abort(), []);
  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [items, busy]);

  const nextId = () => idc.current++;
  const push = (item) => setItems((xs) => [...xs, { id: nextId(), ...item }]);
  const patch = (id, fields) => setItems((xs) => xs.map((x) => (x.id === id ? { ...x, ...fields } : x)));

  function send(textIn) {
    const text = (textIn ?? input).trim();
    if (!text || busy) return;
    setInput("");
    push({ role: "user", text });
    setBusy(true);
    assistantId.current = null;
    let reply = "";
    let triedNow = new Set(tried);
    ctrl.current = streamRegimeCoach(
      { ...context, messages: apiMessages.current, user_input: text, trials: tried.length },
      {
        onToken: ({ text: t }) => {
          reply += t;
          if (assistantId.current == null) {
            const id = nextId();
            assistantId.current = id;
            setItems((xs) => [...xs, { id, role: "assistant", text: reply }]);
          } else {
            patch(assistantId.current, { text: reply });
          }
        },
        onToolRan: ({ summary, tried: keys }) => {
          // text after a tool starts a new bubble
          assistantId.current = null;
          reply = "";
          for (const k of keys || []) triedNow.add(k);
          setTried([...triedNow]);
          push({ role: "tool", text: summary });
        },
        onProposal: (p) => {
          assistantId.current = null;
          reply = "";
          push({ role: "proposal", proposal: p, applied: false });
        },
        onState: ({ messages }) => {
          apiMessages.current = messages;
          memory.messages = messages;
        },
        onError: ({ message }) => push({ role: "error", text: message }),
        onDone: () => setBusy(false),
        onClose: () => setBusy(false),
      },
    );
  }

  function stop() {
    ctrl.current?.abort();
    setBusy(false);
    push({ role: "error", text: "Stopped. That reply wasn't saved; ask again if you need it." });
  }

  function reset() {
    ctrl.current?.abort();
    apiMessages.current = [];
    memory.messages = [];
    setTried([]);
    setBusy(false);
    setItems([{ id: nextId(), role: "assistant", text: WELCOME }]);
  }

  function apply(item) {
    onApply(item.proposal.method, item.proposal.knobs);
    patch(item.id, { applied: true });
  }

  const onlyWelcome = items.length === 1;

  return (
    <div className="flex flex-col h-full rounded-xl border border-line bg-bg-panel/60 overflow-hidden">
      <div className="px-4 py-3 border-b border-line flex items-center gap-2">
        <span className="w-2 h-2 rounded-full bg-accent-cyan shadow-[0_0_8px_#22d3ee]" />
        <span className="text-sm font-medium">Tuning coach</span>
        <span className="text-[11px] text-muted">Claude Opus 5.5 · Tune period only</span>
        <button onClick={reset} className="ml-auto text-[11px] text-muted hover:text-text underline underline-offset-2">
          New chat
        </button>
        <button onClick={onClose} className="text-muted hover:text-text px-1" title="Close">×</button>
      </div>
      <div className="px-4 py-1.5 border-b border-line text-[11px] text-muted">
        Settings tried in this chat: <b className="text-text">{fmtInt(tried.length)}</b>
        {tried.length >= 20 && " · that's a lot of tries: be extra skeptical of the best one"}
      </div>

      <div ref={scrollRef} className="flex-1 overflow-y-auto px-4 py-4 space-y-3">
        {items.map((it) => <Item key={it.id} item={it} catalog={catalog} onApply={() => apply(it)} />)}
        {busy && assistantId.current == null && (
          <div className="text-xs text-muted animate-pulse">working…</div>
        )}
        {onlyWelcome && !busy && (
          <div className="space-y-1.5 pt-1">
            {STARTERS.map((s) => (
              <button key={s} onClick={() => send(s)}
                className="block w-full text-left text-xs rounded-lg border border-line px-3 py-2 text-muted hover:text-text hover:border-accent-blue">
                {s}
              </button>
            ))}
          </div>
        )}
      </div>

      <div className="border-t border-line p-3">
        <div className="flex items-end gap-2">
          <textarea value={input} onChange={(e) => setInput(e.target.value)} rows={2}
            onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); } }}
            placeholder="Ask about these settings…" disabled={busy}
            className="flex-1 resize-none bg-bg border border-line rounded-lg px-3 py-2 text-sm text-text placeholder:text-muted/60 focus:outline-none focus:border-accent-blue disabled:opacity-50" />
          {busy ? (
            <button onClick={stop} className="px-3 py-2 rounded-lg text-sm border border-loss/50 text-loss">Stop</button>
          ) : (
            <button onClick={() => send()} disabled={!input.trim()}
              className="px-4 py-2 rounded-lg text-sm font-medium bg-accent-grad text-white disabled:opacity-30">
              Send
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

function Item({ item, catalog, onApply }) {
  if (item.role === "user") {
    return (
      <div className="flex justify-end">
        <div className="max-w-[85%] rounded-2xl rounded-br-sm bg-accent-blue/15 border border-accent-blue/30 px-3.5 py-2 text-sm whitespace-pre-wrap">
          {item.text}
        </div>
      </div>
    );
  }
  if (item.role === "assistant") {
    return (
      <div className="max-w-[95%] min-w-0 rounded-2xl rounded-bl-sm bg-bg-elev/70 border border-line px-3.5 py-1 text-sm leading-relaxed">
        {item.text ? <Markdown source={item.text} /> : <div className="py-1">…</div>}
      </div>
    );
  }
  if (item.role === "tool") {
    return <div className="text-xs text-muted pl-1">🛠 {item.text}</div>;
  }
  if (item.role === "error") {
    return <div className="rounded-lg border border-loss/40 bg-loss/10 px-3 py-2 text-xs text-loss">{item.text}</div>;
  }
  if (item.role === "proposal") {
    const { method, knobs, reason } = item.proposal;
    const spec = catalog?.methods?.[method];
    return (
      <div className="rounded-xl border border-accent-blue/40 bg-accent-blue/10 p-3 space-y-2">
        <div className="text-[10px] uppercase tracking-wider text-muted">Suggested setting</div>
        <div className="text-sm font-medium">{spec?.label || method}</div>
        <ul className="text-xs space-y-0.5">
          {(spec?.knobs || []).map((k) => (
            <li key={k.key} className="flex justify-between gap-2">
              <span className="text-muted">{k.label}</span>
              <span className="font-mono">{Number.isInteger(k.step) ? fmtInt(knobs[k.key]) : fmtNum(knobs[k.key])}</span>
            </li>
          ))}
        </ul>
        {reason && <p className="text-xs text-muted">{reason}</p>}
        <button onClick={onApply} disabled={item.applied}
          className="px-3 py-1 rounded-md bg-accent-grad text-white text-xs font-medium disabled:opacity-50">
          {item.applied ? "Applied to the sliders" : "Apply"}
        </button>
      </div>
    );
  }
  return null;
}
