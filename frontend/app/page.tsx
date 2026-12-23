"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import PetCompanion from "@/components/PetCompanion";
import {
  ChevronLeftIcon,
  ChevronRightIcon,
  ClipIcon,
  DatabaseIcon,
  GearIcon,
  LeafIcon,
  LogoMark,
  MoonIcon,
  PlusIcon,
  SendIcon,
  SunIcon,
  XIcon,
} from "@/components/Icons";
import {
  API_URL,
  WS_URL,
  apiFetch,
  apiJson,
  clearToken,
  fmtNum,
  getToken,
  safeMood,
  shortHash,
  type PetMood,
} from "@/lib/api";

/* ---------------- types ---------------- */

type Palette = "stone" | "lichen" | "canyon" | "fjord";
type Mode = "light" | "dark";
type User = { user_id: string; name: string; email: string };
type RunSummary = {
  run_id: string;
  title?: string;
  research_question?: string;
  csv_filename?: string;
  csv_hash?: string;
  rows?: number | null;
  status?: string;
  created_at?: string;
  current_node?: string | null;
  completed_nodes?: string[];
  null_result_confirmed?: boolean;
  artifact_versions?: Record<string, number>;
};
type Msg =
  | { id: string; kind: "user"; text: string }
  | { id: string; kind: "phebi"; text: string }
  | { id: string; kind: "notice"; text: string }
  | { id: string; kind: "experiment"; payload: any }
  | { id: string; kind: "critic"; payload: any }
  | { id: string; kind: "report"; report: any };

const NODE_ORDER = [
  { key: "research_lead", label: "Lead" },
  { key: "literature", label: "Literature" },
  { key: "data", label: "Data" },
  { key: "hypothesis", label: "Hypothesis" },
  { key: "experiment", label: "Experiment" },
  { key: "critic", label: "Critic" },
  { key: "report", label: "Report" },
];

const PALETTES: { id: Palette; label: string; light: string; dark: string }[] = [
  { id: "stone", label: "Stone", light: "#1e1e1c", dark: "#2a2d32" },
  { id: "lichen", label: "Lichen", light: "#3b4d3e", dark: "#2a382e" },
  { id: "canyon", label: "Canyon", light: "#8c4a3b", dark: "#5e3229" },
  { id: "fjord", label: "Fjord", light: "#243436", dark: "#223539" },
];

let msgSeq = 0;
const nextId = () => `m${++msgSeq}-${Date.now()}`;
const reqId = () =>
  typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : `${Date.now()}-${Math.random()}`;

/** Copy text with a textarea + execCommand fallback for non-secure (HTTP) origins
 *  where navigator.clipboard is blocked. Returns true on success. */
async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    /* fall through to legacy path */
  }
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.top = "-9999px";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(ta);
    return ok;
  } catch {
    return false;
  }
}

/* ---------------- page ---------------- */

export default function Home() {
  const [booted, setBooted] = useState(false);
  const [palette, setPalette] = useState<Palette>("lichen");
  const [mode, setMode] = useState<Mode>("light");
  const [collapsed, setCollapsed] = useState(false);
  const [zen, setZen] = useState(false);

  const [token, setToken] = useState("");
  const [user, setUser] = useState<User | null>(null);
  const [authMode, setAuthMode] = useState<"login" | "register">("login");
  const [authName, setAuthName] = useState("");
  const [authEmail, setAuthEmail] = useState("");
  const [authPassword, setAuthPassword] = useState("");
  const [authError, setAuthError] = useState("");
  const [authBusy, setAuthBusy] = useState(false);

  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [activeRunId, setActiveRunId] = useState<string | null>(null);
  const [header, setHeader] = useState<RunSummary | null>(null);
  const [currentNode, setCurrentNode] = useState<string | null>(null);
  const [completedNodes, setCompletedNodes] = useState<string[]>([]);
  const [messages, setMessages] = useState<Msg[]>([]);
  const [inputText, setInputText] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [sending, setSending] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [petMood, setPetMood] = useState<PetMood>("idle");
  const [petBubble, setPetBubble] = useState<string | null>(null);
  const [welcomeMessage, setWelcomeMessage] = useState<string | null>(null);

  const wsRef = useRef<WebSocket | null>(null);
  const reconnectTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const dedupeRef = useRef<Set<string>>(new Set());
  const reportedRef = useRef<Set<string>>(new Set());
  const reportTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const bubbleTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const textInputRef = useRef<HTMLInputElement | null>(null);
  const endRef = useRef<HTMLDivElement | null>(null);

  /* ---------- boot: theme + session (runs once) ---------- */
  useEffect(() => {
    const ds = document.documentElement.dataset;
    const p = (["stone", "lichen", "canyon", "fjord"] as Palette[]).includes(ds.palette as Palette)
      ? (ds.palette as Palette)
      : "lichen";
    setPalette(p);
    setMode(ds.mode === "dark" ? "dark" : "light");
    try {
      setCollapsed(localStorage.getItem("axyym-sidebar") === "rail");
      setZen(localStorage.getItem("axyym-zen") === "1");
      const storedUser = localStorage.getItem("axyym-user");
      const storedToken = localStorage.getItem("axyym-token") || "";
      if (storedToken) {
        setToken(storedToken);
        if (storedUser) setUser(JSON.parse(storedUser));
      }
    } catch {
      /* storage unavailable */
    }
    setBooted(true);
  }, []);

  /* ---------- apply theme ---------- */
  useEffect(() => {
    if (!booted) return;
    document.documentElement.dataset.palette = palette;
    document.documentElement.dataset.mode = mode;
    try {
      localStorage.setItem("axyym-palette", palette);
      localStorage.setItem("axyym-mode", mode);
    } catch {
      /* ignore */
    }
  }, [booted, palette, mode]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages]);

  /* ---------- auth helpers ---------- */

  const closeWs = useCallback(() => {
    if (reconnectTimer.current) clearTimeout(reconnectTimer.current);
    const ws = wsRef.current;
    wsRef.current = null;
    try {
      ws?.close();
    } catch {
      /* ignore */
    }
  }, []);

  const handleUnauthorized = useCallback(() => {
    clearToken();
    closeWs();
    setToken("");
    setUser(null);
    setRuns([]);
    setActiveRunId(null);
    setHeader(null);
    setCurrentNode(null);
    setCompletedNodes([]);
    setMessages([]);
    setDrawerOpen(false);
    setSettingsOpen(false);
    setPetMood("idle");
    setPetBubble(null);
  }, [closeWs]);

  const loadRuns = useCallback(async () => {
    try {
      const data = await apiJson<any[]>("/runs", { onUnauthorized: handleUnauthorized });
      if (Array.isArray(data)) setRuns(data);
    } catch {
      /* 401 already handled; other errors keep last list */
    }
  }, [handleUnauthorized]);

  useEffect(() => {
    if (booted && token) void loadRuns();
  }, [booted, token, loadRuns]);

  /* ---------- welcome message from AI ---------- */
  useEffect(() => {
    if (!booted || !token || messages.length !== 0) return;
    (async () => {
      try {
        const data = await apiJson<any>("/welcome", {
          onUnauthorized: handleUnauthorized,
        });
        if (data && data.message) {
          setWelcomeMessage(data.message);
        }
      } catch {
        /* welcome is optional; silent failure is fine */
      }
    })();
  }, [booted, token, messages.length, handleUnauthorized]);

  const showPetBubble = useCallback((text: string, mood: PetMood) => {
    setPetMood(mood);
    setPetBubble(text);
    if (bubbleTimer.current) clearTimeout(bubbleTimer.current);
    bubbleTimer.current = setTimeout(() => setPetBubble(null), 6000);
  }, []);

  const fetchReport = useCallback(
    async (runId: string) => {
      if (reportedRef.current.has(runId)) return;
      reportedRef.current.add(runId);
      try {
        const report = await apiJson<any>(`/report/${runId}`, {
          onUnauthorized: handleUnauthorized,
        });
        setMessages((prev) =>
          prev.some((m) => m.kind === "report")
            ? prev
            : [...prev, { id: nextId(), kind: "report" as const, report }]
        );
      } catch {
        reportedRef.current.delete(runId);
      }
    },
    [handleUnauthorized]
  );

  /* ---------- websocket ---------- */

  const handleWsMessage = useCallback(
    (msg: any) => {
      const type: string = msg?.type || "";
      const payload: any = msg?.payload || {};
      const runId: string = msg?.run_id || activeRunId || "";

      if (type === "ping") {
        try {
          wsRef.current?.send(JSON.stringify({ type: "pong" }));
        } catch {
          /* ignore */
        }
        return;
      }
      if (type === "sync_state") {
        if (payload && payload.run_id) {
          setHeader(payload as RunSummary);
          if (payload.current_node) setCurrentNode(payload.current_node);
          if (Array.isArray(payload.completed_nodes)) setCompletedNodes(payload.completed_nodes);
        }
        return;
      }
      if (type === "node_start") {
        const node = payload.node || payload.current_node;
        if (node) setCurrentNode(node);
        if (Array.isArray(payload.completed_nodes)) setCompletedNodes(payload.completed_nodes);
        const suggestions: Record<string, { text: string; mood: PetMood }> = {
          research_lead: { text: "Planning your research question…", mood: "thinking" },
          literature: { text: "Hunting down papers for you…", mood: "thinking" },
          data: { text: "Peeking at your dataset…", mood: "thinking" },
          hypothesis: { text: "Framing a testable hypothesis…", mood: "thinking" },
          experiment: { text: "Running the real stats now — no guessing!", mood: "thinking" },
          critic: { text: "Auditing the numbers like a tiny detective…", mood: "concerned" },
          report: { text: "Writing up your report…", mood: "celebrating" },
        };
        const suggestion = node ? suggestions[node] : undefined;
        if (suggestion) showPetBubble(suggestion.text, suggestion.mood);
        else setPetMood("thinking");
        return;
      }
      if (type === "node_end") {
        const node = payload.node || payload.current_node;
        if (node) {
          setCurrentNode(node);
          setCompletedNodes((prev) =>
            Array.isArray(payload.completed_nodes)
              ? payload.completed_nodes
              : prev.includes(node)
                ? prev
                : [...prev, node]
          );
        }
        setPetMood("idle");
        return;
      }
      if (type === "experiment_result") {
        const key = payload.artifact_id ? `exp:${payload.artifact_id}` : "";
        if (key && dedupeRef.current.has(key)) return;
        if (key) dedupeRef.current.add(key);
        setMessages((prev) => [...prev, { id: nextId(), kind: "experiment", payload }]);
        setPetMood("idle");
        return;
      }
      if (type === "critic_result") {
        const key = payload.artifact_id ? `crit:${payload.artifact_id}` : "";
        if (key && dedupeRef.current.has(key)) return;
        if (key) dedupeRef.current.add(key);
        setMessages((prev) => [...prev, { id: nextId(), kind: "critic", payload }]);
        setPetMood(
          payload.null_result_confirmed
            ? "celebrating"
            : payload.verdict === "revise"
              ? "concerned"
              : "idle"
        );
        return;
      }
      if (type === "phebi_reply") {
        const text = payload.text || payload.reply || "";
        const mood = safeMood(payload.mood);
        if (text) {
          setMessages((prev) => [...prev, { id: nextId(), kind: "phebi", text }]);
          showPetBubble(text, mood);
        }
        return;
      }
      if (type === "null_result_triggered") {
        showPetBubble("Null result confirmed — valid science!", "celebrating");
        return;
      }
      if (type === "report_complete") {
        setPetMood("celebrating");
        if (runId || activeRunId) void fetchReport(runId || activeRunId || "");
        return;
      }
      if (type === "error" && payload.message) {
        setMessages((prev) => [
          ...prev,
          { id: nextId(), kind: "notice", text: `Error: ${payload.message}` },
        ]);
      }
    },
    [activeRunId, fetchReport, showPetBubble]
  );

  const connectWs = useCallback(
    (runId: string) => {
      closeWs();
      const attempt = () => {
        const tok = getToken(); // fresh token on every (re)connect
        if (!tok) return;
        const ws = new WebSocket(`${WS_URL}/ws/${runId}?token=${encodeURIComponent(tok)}`);
        wsRef.current = ws;
        ws.onmessage = (ev) => {
          try {
            handleWsMessage(JSON.parse(ev.data));
          } catch {
            /* ignore non-JSON frames */
          }
        };
        ws.onclose = (ev) => {
          if (ev.code === 4401 || ev.code === 4403) {
            handleUnauthorized();
            return;
          }
          if (wsRef.current === ws && getToken()) {
            reconnectTimer.current = setTimeout(attempt, 2000);
          }
        };
        ws.onerror = () => {
          try {
            ws.close();
          } catch {
            /* ignore */
          }
        };
      };
      attempt();
    },
    [closeWs, handleUnauthorized, handleWsMessage]
  );

  /* ---------- run lifecycle ---------- */

  const resetRunView = useCallback(() => {
    dedupeRef.current.clear();
    reportedRef.current.clear();
    if (reportTimer.current) clearTimeout(reportTimer.current);
    setMessages([]);
    setHeader(null);
    setCurrentNode(null);
    setCompletedNodes([]);
    setPetMood("idle");
    setPetBubble(null);
  }, []);

  const openRun = useCallback(
    async (runId: string) => {
      closeWs();
      resetRunView();
      setActiveRunId(runId);
      setDrawerOpen(false);
      try {
        const status = await apiJson<RunSummary>(`/status/${runId}`, {
          onUnauthorized: handleUnauthorized,
        });
        setHeader(status);
        setCurrentNode(status.current_node || null);
        setCompletedNodes(status.completed_nodes || []);
        connectWs(runId);
        if (status.status === "complete") {
          // let WS replay (experiment/critic cards) land first, then add report
          reportTimer.current = setTimeout(() => void fetchReport(runId), 1200);
        }
      } catch {
        /* 401 handled globally; 404 keeps previous view */
      }
    },
    [closeWs, connectWs, fetchReport, handleUnauthorized, resetRunView]
  );

  const startNewChat = useCallback(() => {
    closeWs();
    resetRunView();
    setActiveRunId(null);
    setFile(null);
    setInputText("");
    setDrawerOpen(false);
    setSettingsOpen(false);
    if (fileInputRef.current) fileInputRef.current.value = "";
    setTimeout(() => textInputRef.current?.focus(), 50);
  }, [closeWs, resetRunView]);

  const onSend = async () => {
    const text = inputText.trim();
    if (sending) return;

    // New run: with a CSV, or text-only when no run is active (file is optional)
    if (file || !activeRunId) {
      if (!text) {
        showPetBubble("Type a research question first, then send!", "concerned");
        return;
      }
      setSending(true);
      const fileName = file?.name || "text-only";
      try {
        const form = new FormData();
        form.append("research_question", text);
        if (file) form.append("csv_file", file);
        const res = await apiFetch("/run", {
          method: "POST",
          body: form,
          onUnauthorized: handleUnauthorized,
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data?.detail || `Could not start run (${res.status})`);
        const runId: string = data.run_id;
        resetRunView();
        setActiveRunId(runId);
        setHeader({
          run_id: runId,
          title: text,
          research_question: text,
          csv_filename: fileName,
          status: "pending",
        });
        setMessages([{ id: nextId(), kind: "user", text }]);
        setInputText("");
        setFile(null);
        if (fileInputRef.current) fileInputRef.current.value = "";
        connectWs(runId);
        void loadRuns();
      } catch (e: any) {
        setMessages((prev) => [
          ...prev,
          { id: nextId(), kind: "notice", text: e?.message || "Failed to start run" },
        ]);
      } finally {
        setSending(false);
      }
      return;
    }

    if (!text) return;
    if (activeRunId) {
      setMessages((prev) => [...prev, { id: nextId(), kind: "user", text }]);
      setInputText("");
      const ws = wsRef.current;
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(
          JSON.stringify({
            type: "user_question",
            run_id: activeRunId,
            request_id: reqId(),
            payload: { text, source: "text" },
          })
        );
      } else {
        connectWs(activeRunId);
        setMessages((prev) => [
          ...prev,
          { id: nextId(), kind: "notice", text: "Reconnecting…" },
        ]);
      }
      return;
    }

    showPetBubble("Type a question to send — CSV is optional!", "concerned");
  };

  /* ---------- auth actions ---------- */

  const onAuthSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setAuthBusy(true);
    setAuthError("");
    const path = authMode === "register" ? "/auth/register" : "/auth/login";
    const body =
      authMode === "register"
        ? { name: authName.trim(), email: authEmail.trim(), password: authPassword }
        : { email: authEmail.trim(), password: authPassword };
    try {
      const res = await fetch(`${API_URL}${path}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(
          typeof data?.detail === "string" ? data.detail : "Login failed. Please try again."
        );
      }
      localStorage.setItem("axyym-token", data.access_token);
      localStorage.setItem("axyym-user", JSON.stringify(data.user));
      setToken(data.access_token);
      setUser(data.user);
      setAuthPassword("");
    } catch (err: any) {
      setAuthError(err?.message || "Login failed. Please try again.");
    } finally {
      setAuthBusy(false);
    }
  };

  const logout = () => handleUnauthorized();

  /* ---------- derived ---------- */

  const datasets = useMemo(() => {
    const map = new Map<string, { hash: string; name: string; rows: number | null; runs: RunSummary[] }>();
    for (const run of runs) {
      const hash = run.csv_hash || run.run_id;
      const existing = map.get(hash);
      const name = run.csv_filename || `Dataset · ${shortHash(hash)}`;
      if (existing) {
        existing.runs.push(run);
        if (!existing.rows && run.rows) existing.rows = run.rows;
      } else {
        map.set(hash, { hash, name, rows: run.rows ?? null, runs: [run] });
      }
    }
    return Array.from(map.values());
  }, [runs]);

  const initials = (user?.name || user?.email || "A X")
    .split(/\s+/)
    .slice(0, 2)
    .map((w) => w[0]?.toUpperCase() || "")
    .join("");

  const applyPalette = (p: Palette) => setPalette(p);
  const toggleZen = () => {
    setZen((v) => {
      try {
        localStorage.setItem("axyym-zen", v ? "0" : "1");
      } catch {
        /* ignore */
      }
      return !v;
    });
  };
  const toggleCollapsed = () => {
    setCollapsed((v) => {
      try {
        localStorage.setItem("axyym-sidebar", v ? "expanded" : "rail");
      } catch {
        /* ignore */
      }
      return !v;
    });
  };

  /* ---------- render: boot ---------- */

  if (!booted) {
    return (
      <div className="login-shell">
        <LogoMark size={34} />
      </div>
    );
  }

  /* ---------- render: login / register ---------- */

  if (!token) {
    return (
      <div className="login-shell">
        <form className="login-card surface-card" onSubmit={onAuthSubmit}>
          <div className="login-palettes">
            {PALETTES.map((p) => (
              <button
                key={p.id}
                type="button"
                className={`palette-dot${palette === p.id ? " on" : ""}`}
                title={p.label}
                aria-label={`${p.label} palette`}
                style={{ background: `linear-gradient(135deg, ${p.light}, ${p.dark})` }}
                onClick={() => applyPalette(p.id)}
              />
            ))}
            <button
              type="button"
              className="palette-dot"
              title={mode === "light" ? "Dark mode" : "Light mode"}
              aria-label="Toggle light/dark mode"
              style={{ background: "var(--surface)", color: "var(--text-primary)", display: "inline-flex", alignItems: "center", justifyContent: "center" }}
              onClick={() => setMode(mode === "light" ? "dark" : "light")}
            >
              {mode === "light" ? <MoonIcon size={13} /> : <SunIcon size={13} />}
            </button>
          </div>
          <div className="login-brand">
            <LogoMark size={26} />
            <span className="brand-name">AXYYM</span>
          </div>
          <div className="login-sub">Scientific Research Engine</div>

          {authMode === "register" ? (
            <label>
              Name
              <input
                value={authName}
                onChange={(e) => setAuthName(e.target.value)}
                required
                autoComplete="name"
                placeholder="Dr. Sarah Chen"
              />
            </label>
          ) : null}
          <label>
            Email
            <input
              type="email"
              value={authEmail}
              onChange={(e) => setAuthEmail(e.target.value)}
              required
              autoComplete="email"
              placeholder="you@lab.org"
            />
          </label>
          <label>
            Password
            <input
              type="password"
              value={authPassword}
              onChange={(e) => setAuthPassword(e.target.value)}
              required
              minLength={authMode === "register" ? 6 : undefined}
              autoComplete={authMode === "register" ? "new-password" : "current-password"}
              placeholder="••••••••"
            />
          </label>
          <button type="submit" className="login-submit" disabled={authBusy}>
            {authBusy ? "Please wait…" : authMode === "register" ? "Create account" : "Log in"}
          </button>
          {authError ? <div className="login-error">{authError}</div> : null}
          <button
            type="button"
            className="login-toggle"
            onClick={() => {
              setAuthMode(authMode === "login" ? "register" : "login");
              setAuthError("");
            }}
          >
            {authMode === "login" ? "New here? Create an account" : "Already have an account? Log in"}
          </button>
        </form>
      </div>
    );
  }

  /* ---------- render: app ---------- */

  const headerTitle =
    header?.title || header?.research_question || "Research Run";
  const headerMeta = header
    ? `${header.rows ?? "—"} rows · SHA-256: ${shortHash(header.csv_hash)}${header.status ? ` · ${header.status}` : ""}`
    : null;

  return (
    <div className="shell">
      {/* ---------- sidebar ---------- */}
      <aside className={`sidebar surface-card${collapsed ? " sidebar--rail" : ""}`}>
        <div className="brand-row">
          <LogoMark size={22} />
          <span className="brand-name hideable">AXYYM</span>
          <button
            type="button"
            className="icon-btn hideable"
            onClick={toggleCollapsed}
            title="Collapse sidebar"
            aria-label="Collapse sidebar"
          >
            <ChevronLeftIcon />
          </button>
          {collapsed ? (
            <button
              type="button"
              className="icon-btn"
              onClick={toggleCollapsed}
              title="Expand sidebar"
              aria-label="Expand sidebar"
            >
              <ChevronRightIcon />
            </button>
          ) : null}
        </div>

        <button type="button" className="nav-btn" onClick={startNewChat} title="New Chat">
          <PlusIcon />
          <span className="hideable">New Chat</span>
        </button>
        <button
          type="button"
          className="nav-btn nav-btn--ghost"
          onClick={() => setDrawerOpen(true)}
          title="Datasets"
        >
          <DatabaseIcon />
          <span className="hideable">Datasets</span>
        </button>

        <div className="side-label hideable">History</div>
        <div className="history-list">
          {runs.length === 0 ? (
            <div className="history-item hideable muted" style={{ cursor: "default" }}>
              <span>No runs yet</span>
            </div>
          ) : (
            runs.map((run) => (
              <button
                key={run.run_id}
                type="button"
                className={`history-item${run.run_id === activeRunId ? " history-item--active" : ""}`}
                title={run.title || run.research_question || run.run_id}
                onClick={() => void openRun(run.run_id)}
              >
                <span className="dot" />
                <span className="ttl hideable">{run.title || run.research_question || run.csv_filename || run.run_id}</span>
              </button>
            ))
          )}
        </div>

        <div className="side-bottom">
          {settingsOpen ? (
            <div className="settings-pop surface-card">
              <h4>Appearance</h4>
              <div className="seg">
                <button
                  type="button"
                  className={mode === "light" ? "on" : ""}
                  onClick={() => setMode("light")}
                >
                  Light
                </button>
                <button
                  type="button"
                  className={mode === "dark" ? "on" : ""}
                  onClick={() => setMode("dark")}
                >
                  Dark
                </button>
              </div>
              <h4>Palette</h4>
              <div className="palette-dots">
                {PALETTES.map((p) => (
                  <button
                    key={p.id}
                    type="button"
                    className={`palette-dot${palette === p.id ? " on" : ""}`}
                    title={p.label}
                    aria-label={`${p.label} palette`}
                    style={{ background: `linear-gradient(135deg, ${p.light}, ${p.dark})` }}
                    onClick={() => applyPalette(p.id)}
                  />
                ))}
              </div>
              <div className="pop-row">
                <span>Pet companion</span>
                <button type="button" className={!zen ? "on" : ""} onClick={toggleZen}>
                  {!zen ? "On" : "Zen tucked"}
                </button>
              </div>
              <button type="button" className="logout-btn" onClick={logout}>
                Log out
              </button>
            </div>
          ) : null}
          <button
            type="button"
            className="nav-btn nav-btn--ghost"
            onClick={() => setSettingsOpen((v) => !v)}
            title="Settings"
          >
            <GearIcon />
            <span className="hideable">Settings</span>
          </button>
          <div className="user-chip">
            <span className="avatar">{initials || "AX"}</span>
            <span className="hideable">
              <span className="user-name">{user?.name || "Researcher"}</span>
              <span className="user-email" style={{ display: "block" }}>{user?.email}</span>
            </span>
          </div>
        </div>
      </aside>

      {/* ---------- datasets drawer ---------- */}
      {drawerOpen ? (
        <div className="drawer-backdrop" onClick={() => setDrawerOpen(false)}>
          <aside className="drawer surface-card" onClick={(e) => e.stopPropagation()}>
            <div className="drawer-head">
              <h3>Datasets</h3>
              <button type="button" className="icon-btn" onClick={() => setDrawerOpen(false)} aria-label="Close datasets">
                <XIcon />
              </button>
            </div>
            <div className="drawer-sub">
              Every CSV you&apos;ve uploaded, grouped by locked SHA-256 provenance.
            </div>
            {datasets.length === 0 ? (
              <div className="drawer-empty">No datasets yet. Upload a CSV to start your first run.</div>
            ) : (
              datasets.map((ds) => (
                <div key={ds.hash} className="dataset-card">
                  <div className="dataset-name">{ds.name}</div>
                  <div className="dataset-meta mono">
                    {ds.rows ?? "—"} rows · SHA-256 {shortHash(ds.hash)}
                  </div>
                  {ds.runs.map((run) => (
                    <button
                      key={run.run_id}
                      type="button"
                      className="dataset-run"
                      onClick={() => void openRun(run.run_id)}
                      title={run.title || run.research_question || ""}
                    >
                      <span className="dot" style={{ width: 7, height: 7, borderRadius: "50%", background: "var(--accent-user)", flex: "0 0 auto" }} />
                      <span style={{ flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                        {run.title || run.research_question || run.csv_filename || run.run_id}
                      </span>
                      <span className="muted">{run.status || ""}</span>
                    </button>
                  ))}
                </div>
              ))
            )}
          </aside>
        </div>
      ) : null}

      {/* ---------- main ---------- */}
      <main className="main">
        <div className="run-head">
          <h1 className="run-title">{activeRunId ? headerTitle : "AXYYM Research Engine"}</h1>
          {headerMeta ? <div className="run-meta mono">{headerMeta}</div> : null}
          {activeRunId ? (
            <div className="breadcrumb">
              {NODE_ORDER.map((n, i) => {
                const done =
                  completedNodes.includes(n.key) ||
                  (n.key === "report" && header?.status === "complete");
                const active = currentNode === n.key && header?.status !== "complete";
                return (
                  <span key={n.key} style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
                    {i > 0 ? <span className="crumb-sep">→</span> : null}
                    <span className={`crumb${done ? " crumb--done" : ""}${active ? " crumb--active" : ""}`}>
                      {n.label}
                      {active ? " (Active)" : ""}
                    </span>
                  </span>
                );
              })}
            </div>
          ) : null}
        </div>

        <div className="messages">
          {messages.length === 0 ? (
            welcomeMessage ? (
              <div key="welcome" className="bubble bubble--phebi surface-card">
                <div className="card-head">Phebi</div>
                <div className="card-body">{welcomeMessage}</div>
              </div>
            ) : (
              <div className="empty-state">
                Start a research run — type your question and press send.
                <br />
                CSV is optional: attach one for statistical tests, or go text-only for literature synthesis.
              </div>
            )
          ) : (
            messages.map((m) => {
              if (m.kind === "user") {
                return (
                  <div key={m.id} className="bubble bubble--user">
                    {m.text}
                  </div>
                );
              }
              if (m.kind === "phebi") {
                return (
                  <div key={m.id} className="bubble bubble--phebi surface-card">
                    <div className="card-head">Phebi</div>
                    <div className="card-body">{m.text}</div>
                  </div>
                );
              }
              if (m.kind === "notice") {
                return (
                  <div key={m.id} className="muted" style={{ alignSelf: "center", fontSize: 12.5, textAlign: "center" }}>
                    {m.text}
                  </div>
                );
              }
              if (m.kind === "experiment") {
                const p = m.payload || {};
                const r = p.result || {};
                const confs: any[] = Array.isArray(r.confounders) ? r.confounders : [];
                return (
                  <div key={m.id} className="bubble bubble--system surface-card">
                    <div className="card-head">{p.heading || "AXYYM RESEARCH ENGINE / EXPERIMENT PHASE"}</div>
                    <div className="card-body">{p.message || ""}</div>
                    <div className="result-box">
                      {r.status === "skipped" ? (
                        <>
                          <b>Model:</b> {r.model || "Literature synthesis (no dataset)"}
                          <br />
                          <span className="muted">
                            {r.reason || "No statistical experiment was run without a dataset. Attach a CSV to run OLS + BH-FDR tests."}
                          </span>
                        </>
                      ) : (
                        <>
                      <b>Model:</b> {r.model || "OLS Regression"} (n = {r.n ?? "—"}) |{" "}
                      <b>Dependent:</b> {r.dependent_var || r.dependent || "—"}
                      <br />
                      <b>{r.independent_var || r.independent || "Predictor"} Effect (β₁):</b>{" "}
                      {fmtNum(r.coefficient)} (95% CI: {fmtNum((r.ci || [])[0])}, {fmtNum((r.ci || [])[1])}), p{" "}
                      {r.p_value !== undefined && r.p_value !== null && Number(r.p_value) < 0.001
                        ? "< 0.001"
                        : `= ${fmtNum(r.p_value)}`}
                      <br />
                      <b>BH-FDR Adjusted p:</b> p<sub>FDR</sub> = {fmtNum(r.p_fdr ?? r.adjusted_p_bh)}
                      <br />
                      <b>Z-Confounders:</b>{" "}
                      {confs.length
                        ? confs.map((c) => `${c.name} (p = ${fmtNum(c.p_value)})`).join(", ")
                        : "None screened"}
                      {r.registration_tier ? (
                        <>
                          <br />
                          <span className="muted">
                            {r.registration_tier}
                            {r.epistemic_tier ? ` · ${r.epistemic_tier}` : ""}
                          </span>
                        </>
                      ) : null}
                        </>
                      )}
                    </div>
                    {p.artifact_id ? <div className="card-foot mono">{p.artifact_id}</div> : null}
                  </div>
                );
              }
              if (m.kind === "critic") {
                const p = m.payload || {};
                const cohorts: any[] = Array.isArray(p.cohorts) ? p.cohorts : [];
                return (
                  <div key={m.id} className="bubble bubble--system surface-card">
                    <div className="card-head">{p.heading || "AXYYM RESEARCH ENGINE / CRITIC & AUDITOR"}</div>
                    <div className="card-body">{p.message || ""}</div>
                    {cohorts.length ? (
                      <div className="result-box">
                        {cohorts.map((c) => (
                          <div key={c.label} className="cohort-line">
                            <b>{c.label}:</b> n = {c.n ?? "—"}, β = {fmtNum(c.coefficient)}, p = {fmtNum(c.p_value)}
                          </div>
                        ))}
                      </div>
                    ) : null}
                    <div className="chip-row">
                      {p.verdict ? <span className="chip">Verdict: {p.verdict}</span> : null}
                      {p.methodology_valid !== undefined ? (
                        <span className="chip">Methodology: {p.methodology_valid ? "valid" : "invalid"}</span>
                      ) : null}
                      {p.effect_significant !== undefined ? (
                        <span className="chip">Effect: {p.effect_significant ? "significant" : "not significant"}</span>
                      ) : null}
                      {p.suspected_confounder ? (
                        <span className="chip">Confounder: {p.suspected_confounder}</span>
                      ) : null}
                    </div>
                    {p.artifact_id ? <div className="card-foot mono">{p.artifact_id}</div> : null}
                  </div>
                );
              }
              // final report
              const report = m.report || {};
              const badge: string = report.badge || (report.null_result_confirmed ? "NULL_RESULT_CONFIRMED" : "CONFIRMATORY");
              const badgeClass =
                badge === "NULL_RESULT_CONFIRMED"
                  ? "badge badge--null"
                  : badge === "EXPLORATORY"
                    ? "badge badge--exploratory"
                    : "badge badge--confirmatory";
              const title =
                String(report.markdown || "").split("\n")[0].replace(/^#+\s*/, "") || "Final Report";
              return (
                <div key={m.id} className="bubble bubble--system surface-card">
                  <div className="card-head">
                    AXYYM RESEARCH ENGINE / FINAL REPORT
                    <span className={badgeClass}>{badge}</span>
                  </div>
                  <div className="card-body" style={{ fontWeight: 700 }}>{title}</div>
                  {report.confirmatory_section ? (
                    <div className="report-section">
                      <h5>Confirmatory Findings</h5>
                      <div className="card-body">{report.confirmatory_section}</div>
                    </div>
                  ) : null}
                  {report.exploratory_section ? (
                    <div className="report-section">
                      <h5>Exploratory Findings</h5>
                      <div className="card-body">{report.exploratory_section}</div>
                    </div>
                  ) : null}
                  {Array.isArray(report.unresolved_limitations) && report.unresolved_limitations.length ? (
                    <div className="report-section">
                      <h5>Limitations</h5>
                      {report.unresolved_limitations.map((lim: string, i: number) => (
                        <div key={i} className="card-body">• {lim}</div>
                      ))}
                    </div>
                  ) : null}
                  <span style={{ display: "inline-flex", gap: 8, flexWrap: "wrap" }}>
                    <button
                      type="button"
                      className="download-btn"
                      onClick={() => {
                        const blob = new Blob([report.markdown || ""], {
                          type: "text/markdown;charset=utf-8",
                        });
                        const url = URL.createObjectURL(blob);
                        const a = document.createElement("a");
                        a.href = url;
                        a.download = "axyym-report.md";
                        document.body.appendChild(a);
                        a.click();
                        a.remove();
                        setTimeout(() => URL.revokeObjectURL(url), 100);
                      }}
                    >
                      Download report (.md)
                    </button>
                    <button
                      type="button"
                      className="download-btn"
                      onClick={async (ev) => {
                        const btn = ev.currentTarget;
                        const ok = await copyText(report.markdown || "");
                        btn.textContent = ok ? "Copied!" : "Copy failed";
                        setTimeout(() => {
                          btn.textContent = "Copy report";
                        }, 1600);
                      }}
                    >
                      Copy report
                    </button>
                  </span>
                  {Array.isArray(report.artifact_citations) && report.artifact_citations.length ? (
                    <div className="card-foot mono">
                      {report.artifact_citations.map((c: any, i: number) => (
                        <div key={i}>{c.artifact_id} · {c.metric_key}</div>
                      ))}
                    </div>
                  ) : null}
                </div>
              );
            })
          )}
          <div ref={endRef} />
        </div>

        <div className="input-wrap">
          {file ? (
            <div>
              <span className="dataset-chip">
                {file.name} · {(file.size / 1024).toFixed(1)} KB
                <button
                  type="button"
                  aria-label="Remove file"
                  onClick={() => {
                    setFile(null);
                    if (fileInputRef.current) fileInputRef.current.value = "";
                  }}
                >
                  <XIcon size={11} />
                </button>
              </span>
            </div>
          ) : null}
          <form
            className="input-bar surface-card"
            onSubmit={(e) => {
              e.preventDefault();
              void onSend();
            }}
          >
            <button
              type="button"
              className={`attach-btn${file ? " attached" : ""}`}
              onClick={() => fileInputRef.current?.click()}
              title="Attach CSV dataset or PDF paper (optional)"
              aria-label="Attach CSV dataset or PDF paper (optional)"
            >
              <ClipIcon />
            </button>
            <input
              ref={textInputRef}
              type="text"
              value={inputText}
              onChange={(e) => setInputText(e.target.value)}
              placeholder={
                activeRunId
                  ? "Ask AXYYM research assistant… (e.g., check Simpson's paradox)"
                  : "Ask a research question (attach a CSV — optional)"
              }
              aria-label="Research question or follow-up"
            />
            <button
              type="submit"
              className="send-btn"
              disabled={sending || !inputText.trim()}
              title="Send"
              aria-label="Send"
            >
              <SendIcon size={16} />
            </button>
            <input
              ref={fileInputRef}
              type="file"
              accept=".csv,text/csv,.pdf,application/pdf"
              style={{ display: "none" }}
              onChange={(e) => setFile(e.target.files?.[0] || null)}
            />
          </form>
        </div>

        <PetCompanion mood={petMood} tucked={zen} bubbleText={petBubble} onToggleZen={toggleZen} />
      </main>
    </div>
  );
}
