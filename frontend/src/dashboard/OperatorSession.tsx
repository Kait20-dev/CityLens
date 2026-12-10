import { useState } from 'react';
import { apiRequest } from './client';
export function OperatorSession() {
  const [password, setPassword] = useState(''), [busy, setBusy] = useState(false), [status, setStatus] = useState('Сессия хранится в HttpOnly cookie. Сервисный токен не требуется.');
  async function change(action: 'login' | 'logout') {
    if (busy) return;
    setBusy(true); setStatus('Проверка сессии…');
    const submitted = password; setPassword('');
    try {
      await apiRequest('/api/v1/operator/session', { method: action === 'login' ? 'POST' : 'DELETE', ...(action === 'login' ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ password: submitted }) } : {}) });
      setStatus(action === 'login' ? 'Вход выполнен. Медиаплеер можно запустить.' : 'Выход выполнен. Воспроизведение остановлено.');
      window.dispatchEvent(new CustomEvent('citylens-session', { detail: { action } }));
    } catch (error) { setStatus(error instanceof Error ? error.message : 'Ошибка сессии'); }
    finally { setBusy(false); }
  }
  return <details className="operator-session"><summary>Доступ оператора к медиа и отчётам</summary><form onSubmit={event => {event.preventDefault(); void change('login');}}>
    <label>Пароль оператора<input aria-label="Пароль оператора" type="password" autoComplete="current-password" value={password} onChange={event => setPassword(event.target.value)} disabled={busy} /></label>
    <button type="submit" disabled={busy || !password}>Войти</button><button type="button" disabled={busy} onClick={() => void change('logout')}>Выйти</button>
    <p role="status">{status}</p>
  </form></details>;
}
