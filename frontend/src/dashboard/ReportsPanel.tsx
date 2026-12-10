import { useState } from "react";

export function ReportsPanel() {
  const [start, setStart] = useState(new Date(Date.now() - 3600000).toISOString().slice(0, 16));
  const [end, setEnd] = useState(new Date().toISOString().slice(0, 16));
  const [status, setStatus] = useState("");
  const [document, setDocument] = useState<unknown>(null);
  const [id, setId] = useState("");
  const [password, setPassword] = useState("");
  async function login() {
    const response = await fetch("/api/v1/operator/session", {
      method: "POST", headers: { "Content-Type": "application/json" },
      credentials: "same-origin", body: JSON.stringify({ password }),
    });
    setPassword("");
    setStatus(response.ok ? "Вход выполнен" : "Вход недоступен: HTTP " + response.status);
  }
  async function generate() {
    try {
      setStatus("Расчёт");
      const response = await fetch("/api/v1/reports", {
        method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ interval_start: start + ":00Z", interval_end: end + ":00Z" }),
      });
      if (!response.ok) throw new Error("HTTP " + response.status + " — требуется авторизация оператора");
      const job = await response.json();
      setId(job.id);
      for (let attempt = 0; attempt < 100; attempt++) {
        const response = await fetch("/api/v1/reports/" + job.id);
        if (!response.ok) throw new Error("Ошибка получения отчёта");
        const result = await response.json();
        if (result.status === "failed") throw new Error("Генерация завершилась ошибкой");
        if (result.status === "completed") {
          setDocument(result.document);
          setStatus(result.document.generation.fallback_reason
            ? "Готов детерминированный отчёт: " + result.document.generation.fallback_reason : "Готово");
          return;
        }
        setStatus("Генерация");
        await new Promise(resolve => setTimeout(resolve, 1000));
      }
      throw new Error("Превышено время ожидания");
    } catch (error) { setStatus(String(error)); }
  }
  return <section>
    <h2>Аналитический отчёт Backend</h2>
    <label>Пароль оператора <input type="password" autoComplete="current-password" value={password} onChange={e => setPassword(e.target.value)} /></label>
    <button onClick={() => void login()}>Войти</button>
    <button onClick={() => { void fetch("/api/v1/operator/session", {method:"DELETE",credentials:"same-origin"}).then(r => setStatus(r.ok ? "Выход выполнен" : "Ошибка выхода")); }}>Выйти</button>
    <label>Начало UTC <input type="datetime-local" value={start} onChange={e => setStart(e.target.value)} /></label>
    <label>Конец UTC <input type="datetime-local" value={end} onChange={e => setEnd(e.target.value)} /></label>
    <button onClick={() => void generate()}>Сформировать</button>
    <p role="status">{status}</p>
    {id && ["json", "csv", "markdown", "html"].map(format =>
      <a key={format} href={"/api/v1/reports/" + id + "/export/" + format} download>{format} </a>)}
    {document !== null && <pre style={{whiteSpace: "pre-wrap"}}>{JSON.stringify(document, null, 2)}</pre>}
  </section>;
}
