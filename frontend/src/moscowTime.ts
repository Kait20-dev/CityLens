export const MOSCOW = 'Europe/Moscow';
export const moscowDayStart = (date: string) => Date.parse(date + 'T00:00:00+03:00');
export const moscowInput = (ms: number) => new Date(ms + 3 * 3600000).toISOString().slice(0, 16);
export const moscowToday = () => moscowInput(Date.now()).slice(0, 10);
export const clockTime = (iso: string) => new Date(iso).toLocaleTimeString('ru-RU', {
  timeZone: MOSCOW, hour: '2-digit', minute: '2-digit',
});
