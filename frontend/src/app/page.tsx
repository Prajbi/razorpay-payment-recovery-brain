"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";

const API = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

type Recommendation = {
  id: string;
  action_type: string;
  status: string;
  risk_level: string;
  requires_approval: boolean;
  priority_score: number;
  expected_recovery_paise: number;
  rationale: string;
  risks: string[];
};

type Investigation = {
  id: string;
  order_id: string;
  payment_id: string | null;
  status: string;
  failure_category: string;
  risk_level: string;
  verification_status: string;
  revenue_at_risk_paise: number;
  confidence_pct: number;
  root_cause: string;
  ai_explanation: string | null;
  ai_provider: string | null;
  recommendations: Recommendation[];
};

type RecoveryAction = {
  id: string;
  recommendation_id: string;
  order_id: string;
  payment_id: string | null;
  action_type: string;
  status: string;
  simulated: boolean;
  verification_status: string;
  recovered_amount_paise: number;
  error_message: string | null;
  created_at: string;
  completed_at: string | null;
};

type ApprovalRecord = {
  id: string;
  recommendation_id: string;
  action_type: string;
  decision: string;
  note: string | null;
  decided_at: string;
  expected_recovery_paise: number;
  order_id: string;
};

type Dashboard = {
  merchant: { business_name: string; email: string };
  metrics: {
    active_investigations: number;
    revenue_at_risk_paise: number;
    verified_recovered_paise: number;
    total_investigations: number;
    pending_approvals: number;
    risk_distribution: Record<string, number>;
  };
  recovery_actions: { verified_count: number; simulated_count: number };
  investigations: Investigation[];
};

async function request(path: string, token?: string, options: RequestInit = {}) {
  const response = await fetch(`${API}${path}`, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...options.headers,
    },
  });

  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(data.detail || `Request failed (${response.status})`);
  }
  return data;
}

function money(paise: number) {
  return new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    maximumFractionDigits: 0,
  }).format((paise || 0) / 100);
}

function titleCase(value: string) {
  return (value || "unknown").replaceAll("_", " ").replace(/\b\w/g, c => c.toUpperCase());
}

function riskStyle(risk: string) {
  switch ((risk || "").toLowerCase()) {
    case "critical": return "bg-red-50 text-red-700";
    case "high": return "bg-orange-50 text-orange-700";
    case "medium": return "bg-amber-50 text-amber-700";
    default: return "bg-emerald-50 text-emerald-700";
  }
}

export default function Home() {
  const [token, setToken] = useState("");
  const [dashboard, setDashboard] = useState<Dashboard | null>(null);
  const [recoveryActions, setRecoveryActions] = useState<RecoveryAction[]>([]);
  const [approvals, setApprovals] = useState<ApprovalRecord[]>([]);
  const [authMode, setAuthMode] = useState<"login" | "register">("login");
  const [businessName, setBusinessName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [activeTab, setActiveTab] = useState("Overview");
  const [selected, setSelected] = useState<Investigation | null>(null);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  const loadDashboard = useCallback(async (accessToken: string) => {
    setLoading(true);
    setError("");
    try {
      const data = await request("/api/dashboard/summary", accessToken);
      setDashboard(data);
    } catch (err) {
      const message = err instanceof Error ? err.message : "Unable to load dashboard.";
      if (message.toLowerCase().includes("not authenticated")) {
        localStorage.removeItem("recovery_brain_token");
        setToken("");
        setDashboard(null);
      }
      setError(message);
    } finally {
      setLoading(false);
    }
  }, []);

  const loadRecoveryActions = useCallback(async (accessToken: string) => {
    try {
      const data = await request("/api/recovery/actions", accessToken);
      setRecoveryActions(data.items || []);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to load recovery actions.");
    }
  }, []);

  const loadApprovals = useCallback(async (accessToken: string) => {
    try {
      const data = await request("/api/approvals", accessToken);
      setApprovals(data.items || []);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to load approvals.");
    }
  }, []);

  useEffect(() => {
    const saved = localStorage.getItem("recovery_brain_token");
    if (saved) setToken(saved);
  }, []);

  useEffect(() => {
    if (token) loadDashboard(token);
  }, [token, loadDashboard]);

  useEffect(() => {
    if (token && activeTab === "Approvals") loadApprovals(token);
  }, [token, activeTab, loadApprovals]);

  async function authenticate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setLoading(true);
    setError("");
    try {
      const path = authMode === "register" ? "/api/auth/register" : "/api/auth/login";
      const body = authMode === "register"
        ? { business_name: businessName, email, password }
        : { email, password };
      const data = await request(path, undefined, {
        method: "POST",
        body: JSON.stringify(body),
      });
      localStorage.setItem("recovery_brain_token", data.access_token);
      setToken(data.access_token);
      setPassword("");
      setNotice(authMode === "register" ? "Merchant account created." : "Welcome back.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Authentication failed.");
    } finally {
      setLoading(false);
    }
  }

  function logout() {
    localStorage.removeItem("recovery_brain_token");
    setToken("");
    setDashboard(null);
    setRecoveryActions([]);
    setApprovals([]);
    setSelected(null);
    setNotice("You have been logged out.");
  }

  async function decide(recommendationId: string, decision: "approved" | "rejected") {
    if (!token) return;
    setLoading(true);
    setError("");
    try {
      await request(`/api/approvals/recommendations/${recommendationId}`, token, {
        method: "POST",
        body: JSON.stringify({ decision }),
      });
      setNotice(`Recommendation ${decision}.`);
      setSelected(null);
      await loadDashboard(token);
      await loadApprovals(token);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Approval failed.");
    } finally {
      setLoading(false);
    }
  }

  async function execute(recommendationId: string) {
    if (!token) return;
    setLoading(true);
    setError("");
    try {
      await request(`/api/recovery/recommendations/${recommendationId}/execute`, token, {
        method: "POST",
        headers: { "Idempotency-Key": crypto.randomUUID() },
      });
      setNotice("Recovery action submitted. Check its execution status.");
      await loadDashboard(token);
      await loadRecoveryActions(token);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Execution failed.");
    } finally {
      setLoading(false);
    }
  }

  const metrics = dashboard?.metrics;
  const cases = dashboard?.investigations || [];

  if (!token) {
    return (
      <main className="flex min-h-screen items-center justify-center bg-[#f6f7fb] p-5 text-slate-900">
        <form onSubmit={authenticate} className="w-full max-w-md rounded-3xl border border-slate-200 bg-white p-8 shadow-sm">
          <div className="mb-7 flex items-center gap-3">
            <div className="flex h-12 w-12 items-center justify-center rounded-xl bg-indigo-600 text-xl font-black text-white">R</div>
            <div><h1 className="text-xl font-bold">Recovery Brain</h1><p className="text-xs text-slate-400">Intelligent payment recovery</p></div>
          </div>
          <h2 className="text-2xl font-bold">{authMode === "login" ? "Welcome back" : "Create merchant account"}</h2>
          <p className="mt-2 text-sm text-slate-500">Sign in to access your merchant dashboard.</p>
          {authMode === "register" && (
            <label className="mt-5 block text-sm font-medium">Business name
              <input required minLength={2} value={businessName} onChange={e => setBusinessName(e.target.value)} className="mt-2 w-full rounded-xl border border-slate-200 px-4 py-3 outline-none focus:border-indigo-500" placeholder="Your business" />
            </label>
          )}
          <label className="mt-5 block text-sm font-medium">Email
            <input required type="email" value={email} onChange={e => setEmail(e.target.value)} className="mt-2 w-full rounded-xl border border-slate-200 px-4 py-3 outline-none focus:border-indigo-500" placeholder="you@company.com" />
          </label>
          <label className="mt-4 block text-sm font-medium">Password
            <input required type="password" minLength={authMode === "register" ? 10 : 1} value={password} onChange={e => setPassword(e.target.value)} className="mt-2 w-full rounded-xl border border-slate-200 px-4 py-3 outline-none focus:border-indigo-500" placeholder={authMode === "register" ? "At least 10 characters" : "Your password"} />
          </label>
          {error && <p className="mt-4 rounded-xl bg-red-50 p-3 text-sm text-red-700">{error}</p>}
          <button disabled={loading} className="mt-6 w-full rounded-xl bg-indigo-600 px-4 py-3 font-semibold text-white hover:bg-indigo-700 disabled:opacity-50">
            {loading ? "Please wait..." : authMode === "login" ? "Sign in" : "Create account"}
          </button>
          <button type="button" onClick={() => { setAuthMode(authMode === "login" ? "register" : "login"); setError(""); }} className="mt-5 w-full text-sm font-medium text-indigo-600">
            {authMode === "login" ? "New merchant? Create an account" : "Already registered? Sign in"}
          </button>
        </form>
      </main>
    );
  }

  return (
    <main className="min-h-screen bg-[#f6f7fb] text-slate-900">
      <aside className="fixed inset-y-0 left-0 z-20 hidden w-64 flex-col border-r border-slate-200 bg-white px-5 py-6 lg:flex">
        <div className="mb-10 flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-indigo-600 text-lg font-black text-white">R</div>
          <div><div className="text-base font-bold">Recovery Brain</div><div className="text-xs text-slate-400">Intelligent payments</div></div>
        </div>
        <div className="mb-3 px-3 text-[10px] font-bold uppercase tracking-[.18em] text-slate-400">Workspace</div>
        <nav className="space-y-1">
          {["Overview", "Investigations", "Recovery actions", "Approvals"].map((item, index) => (
            <button key={item} onClick={() => {
              setActiveTab(item);
              if (item === "Recovery actions" && token) loadRecoveryActions(token);
            }} className={`flex w-full items-center gap-3 rounded-xl px-3 py-3 text-left text-sm font-medium ${activeTab === item ? "bg-indigo-50 text-indigo-700" : "text-slate-500 hover:bg-slate-50"}`}>
              <span className="w-5 text-center">{["▦", "⌕", "↗", "✓"][index]}</span>{item}
              {item === "Approvals" && metrics?.pending_approvals ? <span className="ml-auto rounded-full bg-red-100 px-2 py-0.5 text-[10px] font-bold text-red-600">{metrics.pending_approvals}</span> : null}
            </button>
          ))}
        </nav>
        <div className="mt-auto rounded-2xl border border-indigo-100 bg-indigo-50 p-4">
          <div className="mb-2 text-xs font-bold text-indigo-800">SIMULATION MODE</div>
          <p className="text-xs leading-5 text-indigo-700">Recovery execution is simulated. No real payments or customer messages are affected.</p>
        </div>
        <div className="mt-5 flex items-center gap-3 border-t border-slate-100 pt-5">
          <div className="flex h-9 w-9 items-center justify-center rounded-full bg-slate-900 text-xs font-bold text-white">RB</div>
          <div className="min-w-0"><div className="truncate text-sm font-semibold">{dashboard?.merchant.business_name || "Merchant"}</div><div className="truncate text-xs text-slate-400">{dashboard?.merchant.email}</div></div>
          <button onClick={logout} className="ml-auto text-xs text-slate-400 hover:text-red-600">Exit</button>
        </div>
      </aside>

      <section className="lg:pl-64">
        <header className="sticky top-0 z-10 flex h-[72px] items-center justify-between border-b border-slate-200 bg-white/90 px-5 backdrop-blur md:px-9">
          <div><div className="text-xs text-slate-400">Merchant workspace / {activeTab}</div><h1 className="text-lg font-bold">{activeTab}</h1></div>
          <div className="flex items-center gap-3">
            <span className="rounded-full border border-indigo-200 bg-indigo-50 px-3 py-1.5 text-[11px] font-bold text-indigo-700">LIVE API DATA</span>
            <button onClick={() => {
              loadDashboard(token);
              if (activeTab === "Recovery actions") loadRecoveryActions(token);
            }} disabled={loading} className="rounded-xl border border-slate-200 px-3 py-2 text-xs font-semibold text-slate-600 hover:bg-slate-50">↻ Refresh</button>
          </div>
        </header>

        <div className="mx-auto max-w-[1500px] space-y-7 p-5 md:p-9">
          {activeTab === "Recovery actions" ? (
            <section className="space-y-6">
              <div className="flex flex-col justify-between gap-3 sm:flex-row sm:items-end">
                <div>
                  <p className="text-sm text-slate-500">{dashboard?.merchant.business_name || "Merchant workspace"}</p>
                  <h2 className="mt-1 text-2xl font-bold md:text-3xl">Recovery execution history</h2>
                  <p className="mt-2 text-sm text-slate-500">Backend records of recovery actions submitted for this merchant.</p>
                </div>
                <span className="text-xs text-slate-400">{recoveryActions.length} recorded actions</span>
              </div>

              <div className="grid gap-4 sm:grid-cols-3">
                <div className="rounded-2xl border border-slate-200 bg-white p-5">
                  <p className="text-sm text-slate-500">Total actions</p>
                  <p className="mt-2 text-2xl font-bold">{recoveryActions.length}</p>
                </div>
                <div className="rounded-2xl border border-slate-200 bg-white p-5">
                  <p className="text-sm text-slate-500">Simulated actions</p>
                  <p className="mt-2 text-2xl font-bold">{recoveryActions.filter(a => a.simulated).length}</p>
                </div>
                <div className="rounded-2xl border border-slate-200 bg-white p-5">
                  <p className="text-sm text-slate-500">Verified recovered</p>
                  <p className="mt-2 text-2xl font-bold">{money(recoveryActions.filter(a => a.verification_status === "verified_paid").reduce((sum, a) => sum + a.recovered_amount_paise, 0))}</p>
                </div>
              </div>

              <div className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm">
                <div className="border-b border-slate-100 p-5">
                  <h3 className="font-bold">Execution records</h3>
                  <p className="mt-1 text-xs text-slate-400">Records retrieved directly from the authenticated recovery API.</p>
                </div>
                <div className="overflow-x-auto">
                  <table className="w-full min-w-[950px] text-left text-sm">
                    <thead className="bg-slate-50 text-[10px] uppercase tracking-wider text-slate-400">
                      <tr>
                        <th className="px-5 py-3">Order</th>
                        <th className="px-5 py-3">Action</th>
                        <th className="px-5 py-3">Execution status</th>
                        <th className="px-5 py-3">Mode</th>
                        <th className="px-5 py-3">Verification</th>
                        <th className="px-5 py-3">Recovered</th>
                        <th className="px-5 py-3">Created</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                      {recoveryActions.map(action => (
                        <tr key={action.id} className="hover:bg-slate-50/70">
                          <td className="px-5 py-4 font-semibold">{action.order_id.slice(0, 13)}…</td>
                          <td className="px-5 py-4 text-xs">{titleCase(action.action_type)}</td>
                          <td className="px-5 py-4">
                            <span className={`rounded-full px-2.5 py-1 text-[10px] font-bold ${action.status === "succeeded" ? "bg-emerald-50 text-emerald-700" : action.status === "failed" ? "bg-red-50 text-red-700" : "bg-amber-50 text-amber-700"}`}>
                              {titleCase(action.status)}
                            </span>
                          </td>
                          <td className="px-5 py-4 text-xs">{action.simulated ? "Simulation" : "Live"}</td>
                          <td className="px-5 py-4 text-xs">{titleCase(action.verification_status)}</td>
                          <td className="px-5 py-4 font-semibold">{money(action.recovered_amount_paise)}</td>
                          <td className="px-5 py-4 text-xs text-slate-500">{new Date(action.created_at).toLocaleString("en-IN")}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  {!recoveryActions.length && (
                    <div className="p-12 text-center">
                      <div className="text-lg font-semibold">No recovery actions yet</div>
                      <p className="mt-2 text-sm text-slate-500">Approved recommendations that are executed will appear here.</p>
                    </div>
                  )}
                </div>
                <div className="border-t border-slate-100 px-5 py-3 text-xs text-slate-400">Merchant-scoped execution records · Simulation mode does not represent actual recovered payments</div>
              </div>
            </section>
          ) : activeTab === "Investigations" ? (
            <section className="space-y-6">
              <div>
                <p className="text-sm font-medium text-indigo-600">PAYMENT INTELLIGENCE</p>
                <h2 className="mt-1 text-2xl font-semibold text-slate-900">Investigations</h2>
                <p className="mt-2 text-sm text-slate-500">Review failed payments, understand root causes and inspect recovery recommendations.</p>
              </div>

              {notice && <div className="rounded-xl border border-emerald-200 bg-emerald-50 p-3 text-sm text-emerald-800">{notice}</div>}
              {error && <div className="rounded-xl border border-red-200 bg-red-50 p-3 text-sm text-red-700">{error}</div>}

              <div className="grid gap-4 sm:grid-cols-3">
                <div className="rounded-2xl border border-slate-200 bg-white p-5">
                  <p className="text-sm text-slate-500">Total investigations</p>
                  <p className="mt-2 text-3xl font-semibold">{cases.length}</p>
                </div>
                <div className="rounded-2xl border border-slate-200 bg-white p-5">
                  <p className="text-sm text-slate-500">Open cases</p>
                  <p className="mt-2 text-3xl font-semibold">{cases.filter(c => c.status === "open").length}</p>
                </div>
                <div className="rounded-2xl border border-slate-200 bg-white p-5">
                  <p className="text-sm text-slate-500">Revenue at risk</p>
                  <p className="mt-2 text-3xl font-semibold">{money(cases.reduce((sum, c) => sum + c.revenue_at_risk_paise, 0))}</p>
                </div>
              </div>

              <div className="overflow-hidden rounded-2xl border border-slate-200 bg-white">
                <div className="border-b border-slate-200 p-5">
                  <h3 className="font-semibold text-slate-900">Payment investigation queue</h3>
                  <p className="mt-1 text-sm text-slate-500">Select a case to view its diagnosis and recommended actions.</p>
                </div>
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-sm">
                    <thead className="bg-slate-50 text-xs uppercase text-slate-500">
                      <tr>
                        <th className="px-5 py-3">Order</th>
                        <th className="px-5 py-3">Failure</th>
                        <th className="px-5 py-3">At risk</th>
                        <th className="px-5 py-3">Risk</th>
                        <th className="px-5 py-3">Status</th>
                        <th className="px-5 py-3">Review</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                      {cases.map(c => (
                        <tr key={c.id}>
                          <td className="px-5 py-4 font-mono text-xs">{c.order_id.slice(0, 13)}…</td>
                          <td className="px-5 py-4">{titleCase(c.failure_category)}</td>
                          <td className="px-5 py-4 font-medium">{money(c.revenue_at_risk_paise)}</td>
                          <td className="px-5 py-4"><span className={`rounded-full px-2 py-1 text-xs ${riskStyle(c.risk_level)}`}>{titleCase(c.risk_level)}</span></td>
                          <td className="px-5 py-4">{titleCase(c.status)}</td>
                          <td className="px-5 py-4">
                            <button onClick={() => setSelected(c)} className="rounded-lg border border-slate-200 px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50">Review case</button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  {cases.length === 0 && <p className="p-6 text-sm text-slate-500">No investigations found.</p>}
                </div>
              </div>
            </section>
          ) : activeTab === "Approvals" ? (
            <section className="space-y-6">
              <div>
                <p className="text-sm font-medium text-indigo-600">GOVERNANCE</p>
                <h2 className="mt-1 text-2xl font-semibold text-slate-900">Approvals</h2>
                <p className="mt-2 text-sm text-slate-500">Review recovery recommendations and track merchant decisions.</p>
              </div>

              {notice && <div className="rounded-xl border border-emerald-200 bg-emerald-50 p-3 text-sm text-emerald-800">{notice}</div>}
              {error && <div className="rounded-xl border border-red-200 bg-red-50 p-3 text-sm text-red-700">{error}</div>}

              <div className="grid gap-4 sm:grid-cols-3">
                <div className="rounded-2xl border bg-white p-5">
                  <p className="text-sm text-slate-500">Awaiting decision</p>
                  <p className="mt-2 text-3xl font-semibold">{cases.flatMap(c => c.recommendations).filter(r => r.requires_approval && r.status === "pending_approval").length}</p>
                </div>
                <div className="rounded-2xl border bg-white p-5">
                  <p className="text-sm text-slate-500">Approved</p>
                  <p className="mt-2 text-3xl font-semibold">{approvals.filter(a => a.decision === "approved").length}</p>
                </div>
                <div className="rounded-2xl border bg-white p-5">
                  <p className="text-sm text-slate-500">Rejected</p>
                  <p className="mt-2 text-3xl font-semibold">{approvals.filter(a => a.decision === "rejected").length}</p>
                </div>
              </div>

              <div className="rounded-2xl border bg-white p-5">
                <h3 className="font-semibold">Pending decisions</h3>
                <div className="mt-4 space-y-3">
                  {cases.flatMap(c => c.recommendations
                    .filter(r => r.requires_approval && r.status === "pending_approval")
                    .map(r => ({...r, order_id: c.order_id})))
                    .map(r => (
                      <div key={r.id} className="rounded-xl border p-4">
                        <p className="font-semibold">{titleCase(r.action_type)}</p>
                        <p className="mt-1 text-xs text-slate-500">Order: {r.order_id}</p>
                        <p className="mt-3 text-sm text-slate-600">{r.rationale}</p>
                        <p className="mt-2 text-sm">Expected recovery: <strong>{money(r.expected_recovery_paise)}</strong></p>
                        <div className="mt-4 flex gap-2">
                          <button disabled={loading} onClick={() => decide(r.id, "approved")} className="rounded-lg bg-emerald-600 px-4 py-2 text-sm text-white disabled:opacity-50">Approve</button>
                          <button disabled={loading} onClick={() => decide(r.id, "rejected")} className="rounded-lg border border-red-200 px-4 py-2 text-sm text-red-700 disabled:opacity-50">Reject</button>
                        </div>
                      </div>
                    ))}
                  {cases.flatMap(c => c.recommendations).filter(r => r.requires_approval && r.status === "pending_approval").length === 0 && (
                    <p className="rounded-xl bg-slate-50 p-5 text-sm text-slate-500">No recommendations are waiting for approval.</p>
                  )}
                </div>
              </div>

              <div className="rounded-2xl border bg-white p-5">
                <h3 className="font-semibold">Decision history</h3>
                <div className="mt-4 overflow-x-auto">
                  <table className="w-full text-left text-sm">
                    <thead className="border-b text-xs uppercase text-slate-500">
                      <tr><th className="py-3 pr-4">Order</th><th className="py-3 pr-4">Action</th><th className="py-3 pr-4">Decision</th><th className="py-3 pr-4">Expected recovery</th><th className="py-3">Date</th></tr>
                    </thead>
                    <tbody className="divide-y">
                      {approvals.map(a => (
                        <tr key={a.id}>
                          <td className="py-3 pr-4 font-mono text-xs">{a.order_id.slice(0, 12)}…</td>
                          <td className="py-3 pr-4">{titleCase(a.action_type)}</td>
                          <td className="py-3 pr-4">{titleCase(a.decision)}</td>
                          <td className="py-3 pr-4">{money(a.expected_recovery_paise)}</td>
                          <td className="py-3">{new Date(a.decided_at).toLocaleString("en-IN")}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  {approvals.length === 0 && <p className="mt-4 text-sm text-slate-500">No approval decisions recorded yet.</p>}
                </div>
              </div>
            </section>
          ) : (
            <>
          <div className="flex flex-col justify-between gap-4 sm:flex-row sm:items-end">
            <div><p className="text-sm text-slate-500">{dashboard?.merchant.business_name || "Merchant workspace"}</p><h2 className="mt-1 text-2xl font-bold md:text-3xl">Payment recovery overview</h2><p className="mt-2 text-sm text-slate-500">Investigate payment failures and manage recommended recovery actions.</p></div>
            <span className="text-xs text-slate-400">{metrics?.total_investigations ?? 0} total investigations</span>
          </div>

          {notice && <div className="flex items-center justify-between rounded-xl border border-indigo-100 bg-indigo-50 px-4 py-3 text-sm text-indigo-800"><span>{notice}</span><button onClick={() => setNotice("")}>✕</button></div>}
          {error && <div className="flex items-center justify-between rounded-xl border border-red-100 bg-red-50 px-4 py-3 text-sm text-red-700"><span>{error}</span><button onClick={() => setError("")}>✕</button></div>}

          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
            {[
              ["Revenue at risk", money(metrics?.revenue_at_risk_paise || 0), "Open investigations"],
              ["Verified recovered", money(metrics?.verified_recovered_paise || 0), `${dashboard?.recovery_actions.verified_count || 0} verified actions`],
              ["Open investigations", String(metrics?.active_investigations || 0), "Awaiting resolution"],
              ["Pending approvals", String(metrics?.pending_approvals || 0), "Require merchant review"],
            ].map(([label, value, sub], index) => (
              <div key={label} className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
                <div className="flex items-center justify-between"><span className="text-sm font-medium text-slate-500">{label}</span><span className={`flex h-9 w-9 items-center justify-center rounded-xl text-lg ${["bg-orange-50 text-orange-600","bg-emerald-50 text-emerald-600","bg-indigo-50 text-indigo-600","bg-violet-50 text-violet-600"][index]}`}>{["◉","↗","⌕","✓"][index]}</span></div>
                <div className="mt-4 text-2xl font-bold">{value}</div><div className="mt-1 text-xs text-slate-400">{sub}</div>
              </div>
            ))}
          </div>

          <div className="grid gap-5 xl:grid-cols-3">
            <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm xl:col-span-2">
              <h3 className="font-bold">Investigation overview</h3><p className="mt-1 text-xs text-slate-400">Current merchant data from the backend</p>
              <div className="mt-6 grid grid-cols-2 gap-4 sm:grid-cols-4">
                {["critical","high","medium","low"].map((risk, i) => (
                  <div key={risk} className="rounded-xl bg-slate-50 p-4"><div className="text-xs text-slate-500">{titleCase(risk)}</div><div className="mt-2 text-2xl font-bold">{metrics?.risk_distribution?.[risk] || 0}</div><div className="mt-1 text-[10px] text-slate-400">Active cases</div></div>
                ))}
              </div>
              <div className="mt-6 rounded-xl border border-slate-100 p-4 text-sm text-slate-600">Verified recovery counts only amounts confirmed as paid. Simulated executions are tracked separately and do not count as recovered revenue.</div>
            </div>
            <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
              <h3 className="font-bold">Recovery activity</h3><p className="mt-1 text-xs text-slate-400">Execution summary</p>
              <div className="mt-6 space-y-5">
                <div><div className="flex justify-between text-sm"><span className="text-slate-500">Verified actions</span><strong>{dashboard?.recovery_actions.verified_count || 0}</strong></div><div className="mt-2 h-2 rounded-full bg-emerald-100"><div className="h-2 rounded-full bg-emerald-500" style={{width: dashboard?.recovery_actions.verified_count ? "100%" : "0%"}} /></div></div>
                <div><div className="flex justify-between text-sm"><span className="text-slate-500">Simulated actions</span><strong>{dashboard?.recovery_actions.simulated_count || 0}</strong></div><div className="mt-2 h-2 rounded-full bg-indigo-100"><div className="h-2 rounded-full bg-indigo-500" style={{width: dashboard?.recovery_actions.simulated_count ? "100%" : "0%"}} /></div></div>
              </div>
              <div className="mt-7 rounded-xl bg-indigo-50 p-3 text-xs leading-5 text-indigo-800">All recovery execution in this build is simulation-only.</div>
            </div>
          </div>

          <div className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm">
            <div className="flex flex-col justify-between gap-3 border-b border-slate-100 p-5 sm:flex-row sm:items-center">
              <div><h3 className="font-bold">Payment investigations</h3><p className="mt-1 text-xs text-slate-400">Real investigation records belonging to this merchant.</p></div>
              <span className="text-xs text-slate-400">{cases.length} records</span>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full min-w-[760px] text-left text-sm">
                <thead className="bg-slate-50 text-[10px] uppercase tracking-wider text-slate-400"><tr><th className="px-5 py-3">Order / Investigation</th><th className="px-5 py-3">Payment issue</th><th className="px-5 py-3">At risk</th><th className="px-5 py-3">Risk</th><th className="px-5 py-3">Status</th><th className="px-5 py-3">Review</th></tr></thead>
                <tbody className="divide-y divide-slate-100">
                  {cases.map(item => (
                    <tr key={item.id} className="hover:bg-slate-50/70">
                      <td className="px-5 py-4"><div className="font-semibold">{item.order_id.slice(0, 13)}…</div><div className="mt-1 text-xs text-slate-400">{item.id.slice(0, 13)}…</div></td>
                      <td className="max-w-[230px] px-5 py-4 text-xs text-slate-600">{titleCase(item.failure_category)}</td>
                      <td className="px-5 py-4 font-semibold">{money(item.revenue_at_risk_paise)}</td>
                      <td className="px-5 py-4"><span className={`rounded-full px-2.5 py-1 text-[10px] font-bold ${riskStyle(item.risk_level)}`}>{titleCase(item.risk_level)}</span></td>
                      <td className="px-5 py-4 text-xs text-slate-500">{titleCase(item.status)}</td>
                      <td className="px-5 py-4"><button onClick={() => setSelected(item)} className="font-semibold text-indigo-600 hover:text-indigo-800">Review →</button></td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {!cases.length && <div className="p-12 text-center"><div className="text-lg font-semibold">No investigations yet</div><p className="mt-2 text-sm text-slate-500">Your merchant workspace is connected. Investigation records will appear here when created through the API.</p></div>}
            </div>
            <div className="border-t border-slate-100 px-5 py-3 text-xs text-slate-400">Merchant-scoped backend data · No fabricated sample records</div>
          </div>
          <footer className="pb-3 text-center text-xs text-slate-400">Recovery Brain · AI-assisted payment investigation · Simulation environment</footer>
            </>
          )}
        </div>
      </section>

      {selected && (
        <div className="fixed inset-0 z-40 flex items-center justify-center overflow-y-auto bg-slate-950/40 p-4" onClick={() => setSelected(null)}>
          <div className="my-6 w-full max-w-2xl rounded-2xl bg-white p-6 shadow-2xl" onClick={e => e.stopPropagation()}>
            <div className="flex items-start justify-between"><div><div className="text-xs font-semibold text-indigo-600">INVESTIGATION</div><h2 className="mt-1 text-xl font-bold">Case review</h2></div><button onClick={() => setSelected(null)} className="rounded-lg px-2 py-1 text-slate-400 hover:bg-slate-100">✕</button></div>
            <div className="mt-5 rounded-xl bg-slate-50 p-4">
              <div className="text-xs text-slate-400">Order ID</div><div className="mt-1 break-all text-sm font-semibold">{selected.order_id}</div>
              <div className="mt-4 grid grid-cols-2 gap-4"><div><div className="text-xs text-slate-400">Failure category</div><div className="mt-1 text-sm font-semibold">{titleCase(selected.failure_category)}</div></div><div><div className="text-xs text-slate-400">Revenue at risk</div><div className="mt-1 text-sm font-semibold">{money(selected.revenue_at_risk_paise)}</div></div></div>
              <div className="mt-4 text-xs text-slate-400">Root cause</div><p className="mt-1 text-sm leading-6 text-slate-700">{selected.root_cause || "No root cause explanation available."}</p>
            </div>
            <div className="mt-4 rounded-xl border border-indigo-100 bg-indigo-50 p-4"><div className="text-xs font-bold text-indigo-800">INVESTIGATION EXPLANATION · {selected.ai_provider || "RULE BASED"}</div><p className="mt-2 text-sm leading-6 text-indigo-900">{selected.ai_explanation || "No additional AI explanation is available for this investigation."}</p><p className="mt-2 text-xs text-indigo-700">Confidence: {selected.confidence_pct ?? "N/A"}%</p></div>
            <h3 className="mt-6 font-bold">Recovery recommendations</h3>
            <div className="mt-3 space-y-3">
              {selected.recommendations.map(rec => (
                <div key={rec.id} className="rounded-xl border border-slate-200 p-4">
                  <div className="flex flex-wrap items-center justify-between gap-2"><strong className="text-sm">{titleCase(rec.action_type)}</strong><span className={`rounded-full px-2.5 py-1 text-[10px] font-bold ${riskStyle(rec.risk_level)}`}>{titleCase(rec.risk_level)}</span></div>
                  <p className="mt-2 text-sm text-slate-600">{rec.rationale}</p>
                  <div className="mt-2 text-xs text-slate-400">Expected recovery: {money(rec.expected_recovery_paise)} · Priority: {rec.priority_score} · {titleCase(rec.status)}</div>
                  {rec.risks?.length > 0 && <ul className="mt-2 list-inside list-disc text-xs text-amber-700">{rec.risks.map((risk, i) => <li key={i}>{risk}</li>)}</ul>}
                  <div className="mt-3 flex flex-wrap gap-2">
                    {rec.status === "pending_approval" && rec.requires_approval && <>
                      <button disabled={loading} onClick={() => decide(rec.id, "rejected")} className="rounded-lg border border-slate-200 px-3 py-2 text-xs font-semibold text-slate-600 disabled:opacity-50">Reject</button>
                      <button disabled={loading} onClick={() => decide(rec.id, "approved")} className="rounded-lg bg-indigo-600 px-3 py-2 text-xs font-semibold text-white disabled:opacity-50">Approve</button>
                    </>}
                    {["approved", "auto_approved"].includes(rec.status) && <button disabled={loading} onClick={() => execute(rec.id)} className="rounded-lg bg-indigo-600 px-3 py-2 text-xs font-semibold text-white disabled:opacity-50">Execute simulation</button>}
                  </div>
                </div>
              ))}
              {!selected.recommendations.length && <p className="rounded-xl bg-slate-50 p-4 text-sm text-slate-500">No recovery recommendations are attached to this investigation.</p>}
            </div>
            <p className="mt-5 text-xs leading-5 text-slate-400">Execution is simulation-only. Approval and execution requests are sent to the authenticated backend.</p>
          </div>
        </div>
      )}
    </main>
  );
}
