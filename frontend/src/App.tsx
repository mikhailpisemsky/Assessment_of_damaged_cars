import { useState, useEffect, useRef } from "react";
import "./App.css";

const API = "http://localhost:8000/api/v1";

type Role = "head" | "mechanic" | "senior_mechanic" | "observer";

interface MeInfo { email: string; role: Role; }
interface Offer { source: string; price: number; url: string; published_at: string; }
interface Factor { name: string; value: string; impact: string; weight: number; source: string; }
interface Item {
  id: number; part: string; suitability: string; ai_suitability: string;
  confidence: number; factors: Factor[]; key_tokens: string[];
  median_price: number | null; offers_count: number; data_quality_flag: string;
  reference_price?: number | null; reference_basis?: string | null;
  manual_price: number | null; manual_included_in_total: boolean | null;
  included_in_total: boolean; offers: Offer[];
}
interface Assessment {
  id: number; status: string; stage: string;
  vehicle: { vin: string | null; make: string; model: string; year: number | null; source: string };
  mileage: number | null; region: string; damage_description: string;
  disassembly_cost: number; items: Item[];
  calculation: { sum_median_included: number; disassembly_cost: number; recommended_total: number };
}
interface AssessmentRow {
  id: number; make: string; model: string; year: number | null;
  status: string; stage: string; recommended_total: number | null;
}

/* ------- токены: доступ извне только через эти функции ------- */
let accessToken: string | null = localStorage.getItem("access_token");
let refreshToken: string | null = localStorage.getItem("refresh_token");

function storeTokens(a: string, r: string) {
  accessToken = a; refreshToken = r;
  localStorage.setItem("access_token", a);
  localStorage.setItem("refresh_token", r);
}
function clearTokens() {
  accessToken = null; refreshToken = null;
  localStorage.removeItem("access_token");
  localStorage.removeItem("refresh_token");
}

let refreshingPromise: Promise<boolean> | null = null;

async function doRefresh(): Promise<boolean> {
  if (!refreshToken) return false;
  const res = await fetch(`${API}/auth/refresh`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ refresh_token: refreshToken }),
  });
  if (!res.ok) return false;
  const data = await res.json();
  storeTokens(data.access_token, data.refresh_token);
  return true;
}

/* Единая обёртка: авторизация + один авто-refresh при 401.
   refreshingPromise гарантирует, что параллельные 401 вызовут
   только ОДИН запрос refresh, а не несколько (ротация не ломается). */
async function api(path: string, options: RequestInit = {}, isRetry = false): Promise<Response> {
  const headers: Record<string, string> = {
    ...((options.headers as Record<string, string>) || {}),
  };
  if (accessToken) headers["Authorization"] = `Bearer ${accessToken}`;
  const res = await fetch(API + path, { ...options, headers });
  if (res.status === 401 && !isRetry) {
    if (!refreshingPromise) {
      refreshingPromise = doRefresh().finally(() => { refreshingPromise = null; });
    }
    const ok = await refreshingPromise;
    if (ok) return api(path, options, true);
    clearTokens();
  }
  return res;
}

const ROLE_LABEL: Record<Role, string> = {
  head: "Руководитель",
  mechanic: "Механик",
  senior_mechanic: "Старший механик",
  observer: "Наблюдатель",
};

const SUIT_LABEL: Record<string, string> = {
  usable: "Годна", conditionally: "Условно годна", not_usable: "Не годна",
};
const FLAG_LABEL: Record<string, string> = {
  ok: "Данные есть", low_data_confidence: "Мало данных", no_market_price: "Нет рыночных цен",
};
const FACTOR_SOURCE: Record<string, string> = {
  image: "Фото", text: "Описание", structured: "Данные авто", rule: "Правило износа",
};
const STAGES = ["catalog", "ai", "parsing", "calculated"];
const STAGE_LABEL: Record<string, string> = {
  queued: "В очереди", catalog: "Каталог", ai: "AI-анализ", parsing: "Цены рынка", calculated: "Расчёт готов",
};

const DEMO_ACCOUNTS: { email: string; role: Role }[] = [
  { email: "head@demo.ru", role: "head" },
  { email: "mech@demo.ru", role: "mechanic" },
  { email: "senior@demo.ru", role: "senior_mechanic" },
  { email: "observer@demo.ru", role: "observer" },
];

function fmtMoney(v: number | null | undefined): string {
  if (v === null || v === undefined) return "—";
  return Math.round(v).toLocaleString("ru-RU") + " ₽";
}

function LoginScreen({ onLogin }: { onLogin: (u: MeInfo) => void }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setError(""); setBusy(true);
    try {
      const res = await fetch(`${API}/auth/login`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email, password }),
      });
      if (!res.ok) { setError("Неверный email или пароль"); setBusy(false); return; }
      const data = await res.json();
      storeTokens(data.access_token, data.refresh_token);
      const meRes = await api("/auth/me");
      if (meRes.ok) onLogin(await meRes.json());
      else { setError("Не удалось получить профиль"); }
    } catch {
      setError("Сервер недоступен. Запущен ли backend на порту 8000?");
    }
    setBusy(false);
  }

  return (
    <div className="login-wrap">
      <div className="card login-card">
        <div className="brand">
          <div className="brand-badge">AB</div>
          <div>
            <div className="brand-name">Assessment of Damaged Cars</div>
            <div className="brand-sub">демо-режим · мок-AI и мок-парсер</div>
          </div>
        </div>
        <h2>Вход в систему</h2>
        <form onSubmit={submit} className="login-form">
          <label>Email
            <input type="email" value={email} onChange={e => setEmail(e.target.value)}
                   placeholder="mech@demo.ru" required autoFocus />
          </label>
          <label>Пароль
            <input type="password" value={password} onChange={e => setPassword(e.target.value)}
                   placeholder="demo1234" required />
          </label>
          {error && <div className="login-error">{error}</div>}
          <button className="btn primary" type="submit" disabled={busy}>
            {busy ? "Входим…" : "Войти"}
          </button>
        </form>
        <div className="demo-accounts">
          <div className="hint">Тестовые аккаунты (пароль у всех demo1234) — кликните, чтобы подставить:</div>
          <div className="chips">
            {DEMO_ACCOUNTS.map(a => (
              <button key={a.email} className="chip" type="button"
                      onClick={() => { setEmail(a.email); setPassword("demo1234"); }}>
                {ROLE_LABEL[a.role]} · {a.email}
              </button>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

export default function App() {
  const [user, setUser] = useState<MeInfo | null>(null);
  const [checking, setChecking] = useState(true);
  const [assessments, setAssessments] = useState<AssessmentRow[]>([]);
  const [current, setCurrent] = useState<Assessment | null>(null);
  const [form, setForm] = useState({
    vin: "", make: "", model: "", year: "", mileage: "", damage_description: "",
  });
  const timerRef = useRef<number | null>(null);

  useEffect(() => {
    (async () => {
      if (!accessToken) { setChecking(false); return; }
      const res = await api("/auth/me");
      if (res.ok) setUser(await res.json());
      else clearTokens();
      setChecking(false);
    })();
  }, []);

  const canEdit = user?.role === "mechanic" || user?.role === "senior_mechanic";

  async function loadList() {
    const res = await api("/assessments");
    if (res.ok) setAssessments(await res.json());
  }
  useEffect(() => { if (user) loadList(); }, [user]);

  /* опрос статуса активной оценки */
  useEffect(() => {
    if (!current) return;
    if (current.status === "calculated" || current.status === "failed") return;
    timerRef.current = window.setTimeout(async () => {
      const res = await api(`/assessments/${current.id}/status`);
      if (!res.ok) return;
      const s = await res.json();
      if (s.status === current.status && s.stage === current.stage) { return; }
      const full = await api(`/assessments/${current.id}`);
      if (full.ok) setCurrent(await full.json());
    }, 1200);
    return () => { if (timerRef.current) window.clearTimeout(timerRef.current); };
  }, [current]);

  async function createAssessment(e: React.FormEvent) {
    e.preventDefault();
    const res = await api("/assessments", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        vin: form.vin, make: form.make, model: form.model,
        year: form.year ? Number(form.year) : null,
        mileage: form.mileage ? Number(form.mileage) : null,
        region: "Екатеринбург",
        damage_description: form.damage_description,
      }),
    });
    if (!res.ok) return;
    const created = await res.json();
    const full = await api(`/assessments/${created.id}`);
    if (full.ok) setCurrent(await full.json());
    loadList();
  }

  async function patchItem(itemId: number, patch: Record<string, unknown>) {
    if (!current) return;
    const res = await api(`/assessments/${current.id}/items`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify([{ item_id: itemId, ...patch }]),
    });
    if (res.ok) {
      const full = await api(`/assessments/${current.id}`);
      if (full.ok) setCurrent(await full.json());
    }
  }

  function logout() {
    clearTokens();
    setUser(null);
    setCurrent(null);
    setAssessments([]);
  }

  if (checking) return <div className="login-wrap"><div className="card">Загрузка…</div></div>;
  if (!user) return <LoginScreen onLogin={setUser} />;

  const stageIndex = current ? STAGES.indexOf(current.stage) : -1;

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <div className="brand-badge">AB</div>
          <div>
            <div className="brand-name">Assessment of Damaged Cars</div>
            <div className="brand-sub">демо-режим · мок-AI и мок-парсер</div>
          </div>
        </div>
        <div className="topbar-right">
          <span className={`chip role-chip ${user.role}`}>{ROLE_LABEL[user.role]}</span>
          <span className="user-email">{user.email}</span>
          <button className="btn ghost" onClick={logout}>Выйти</button>
        </div>
      </header>

      <main className="content">
        {canEdit && (
          <section className="card">
            <h2>Новая оценка</h2>
            <form className="grid-form" onSubmit={createAssessment}>
              <label>VIN <input value={form.vin} onChange={e => setForm({ ...form, vin: e.target.value })} placeholder="можно не заполнять" /></label>
              <label>Марка <input value={form.make} onChange={e => setForm({ ...form, make: e.target.value })} placeholder="Lada" /></label>
              <label>Модель <input value={form.model} onChange={e => setForm({ ...form, model: e.target.value })} placeholder="Vesta" /></label>
              <label>Год <input type="number" value={form.year} onChange={e => setForm({ ...form, year: e.target.value })} placeholder="2018" /></label>
              <label>Пробег, км <input type="number" value={form.mileage} onChange={e => setForm({ ...form, mileage: e.target.value })} placeholder="98000" /></label>
              <label className="span2">Описание повреждений
                <textarea value={form.damage_description} onChange={e => setForm({ ...form, damage_description: e.target.value })}
                          placeholder="Удар в переднее левое крыло, разрушена передняя подвеска, бампер треснул" />
              </label>
              <div className="span2">
                <button className="btn primary" type="submit">Оценить</button>
              </div>
            </form>
          </section>
        )}

        {current && (
          <section className="card">
            <h2>Оценка #{current.id} · {current.vehicle.make} {current.vehicle.model}
              {current.vehicle.year ? ` ${current.vehicle.year}` : ""}
            </h2>

            <div className="stages">
              {STAGES.map((s, i) => (
                <div key={s} className={`stage ${i < stageIndex ? "done" : ""} ${i === stageIndex ? "active" : ""}`}>
                  {STAGE_LABEL[s]}
                </div>
              ))}
            </div>

            <div className="total-card">
              <div>
                <div className="total-label">Рекомендуемая цена выкупа</div>
                <div className="total-value">{fmtMoney(current.calculation.recommended_total)}</div>
                <div className="total-note">
                  Сумма годных деталей {fmtMoney(current.calculation.sum_median_included)}
                  {" − "}разборка {fmtMoney(current.calculation.disassembly_cost)}
                </div>
              </div>
              <a className="btn primary" href={`${API}/assessments/${current.id}/export`}
                 onClick={(e) => e.preventDefault()}
                 onMouseDown={async (e) => {
                   e.preventDefault();
                   const res = await api(`/assessments/${current.id}/export`);
                   const blob = await res.blob();
                   const url = URL.createObjectURL(blob);
                   const a = document.createElement("a");
                   a.href = url; a.download = `assessment_${current.id}.json`; a.click();
                   URL.revokeObjectURL(url);
                 }}>Скачать JSON</a>
            </div>

            <table className="items-table">
              <thead>
                <tr>
                  <th>Деталь</th><th>Решение</th><th>Цена</th><th>Данные</th>
                  {canEdit && <th>В итог</th>}
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {current.items.map(it => (
                  <tr key={it.id} className={it.included_in_total ? "" : "dim"}>
                    <td className="part-name">
                      {it.part}
                      {it.key_tokens[0] !== "-" && (
                        <div className="tokens">{it.key_tokens.map(t => <span key={t}>«{t}»</span>)}</div>
                      )}
                    </td>
                    <td>
                      <span className={`chip suit-${it.suitability}`}>{SUIT_LABEL[it.suitability] || it.suitability}</span>
                      <div className="muted">уверенность {Math.round((it.confidence || 0) * 100)}%</div>
                    </td>
                    <td>
                      <input className="price-input" disabled={!canEdit}
                             placeholder={it.median_price !== null ? String(Math.round(it.median_price)) : "нет цены"}
                             value={it.manual_price ?? ""}
                             onChange={e => patchItem(it.id, { manual_price: e.target.value === "" ? null : Number(e.target.value) })} />
                      {it.reference_basis && <div className="muted">{it.reference_basis}</div>}
                    </td>
                    <td>
                      <span className={`chip flag-${it.data_quality_flag}`}>{FLAG_LABEL[it.data_quality_flag] || it.data_quality_flag}</span>
                      <div className="muted">{it.offers_count} объявл.</div>
                    </td>
                    {canEdit && (
                      <td>
                        <input type="checkbox" disabled={!canEdit} checked={it.included_in_total}
                               onChange={e => patchItem(it.id, { manual_included_in_total: e.target.checked })} />
                      </td>
                    )}
                    <td className="expand-cell">
                      <Expandable label={`Почему так? (${it.factors.length})`}>
                        {it.factors.map((f, i) => (
                          <div key={i} className="factor">
                            <span className={`chip src-${f.source}`}>{FACTOR_SOURCE[f.source] || f.source}</span>
                            <b>{f.value}</b>
                            <span className="muted">вклад {Math.round(f.weight * 100)}%</span>
                          </div>
                        ))}
                      </Expandable>
                      <Expandable label={`Офферы (${it.offers.length})`}>
                        {it.offers.length === 0 && <div className="muted">Объявлений не найдено</div>}
                        {it.offers.map((o, i) => (
                          <div key={i} className="offer">
                            <span className={`chip src-${o.source === "avito" ? "text" : "structured"}`}>
                              {o.source === "avito" ? "Авито" : "Авто.ру"}
                            </span>
                            <b>{fmtMoney(o.price)}</b>
                            <a href={o.url} target="_blank" rel="noreferrer" className="demo-link">объявление ↗</a>
                            <span className="muted">от {o.published_at}</span>
                          </div>
                        ))}
                      </Expandable>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>
        )}

        <section className="card">
          <h2>История оценок</h2>
          <table className="items-table">
            <thead>
              <tr><th>#</th><th>Автомобиль</th><th>Статус</th><th>Итог</th><th></th></tr>
            </thead>
            <tbody>
              {assessments.map(a => (
                <tr key={a.id}>
                  <td>{a.id}</td>
                  <td>{a.make} {a.model} {a.year || ""}</td>
                  <td><span className={`chip status-${a.status}`}>{a.status}</span></td>
                  <td>{fmtMoney(a.recommended_total)}</td>
                  <td>
                    <button className="btn ghost" onClick={async () => {
                      const res = await api(`/assessments/${a.id}`);
                      if (res.ok) setCurrent(await res.json());
                      window.scrollTo({ top: 0, behavior: "smooth" });
                    }}>Открыть</button>
                  </td>
                </tr>
              ))}
              {assessments.length === 0 && (
                <tr><td colSpan={5} className="muted">Пока нет оценок</td></tr>
              )}
            </tbody>
          </table>
        </section>
      </main>
    </div>
  );
}

function Expandable({ label, children }: { label: string; children: React.ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="expand">
      <button className="btn tiny" onClick={() => setOpen(!open)}>{open ? "▲ " : "▼ "}{label}</button>
      {open && <div className="expand-body">{children}</div>}
    </div>
  );
}
