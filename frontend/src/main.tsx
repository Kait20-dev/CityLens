import { createRoot } from 'react-dom/client';

const root = document.getElementById('root');
if (!root) {
  throw new Error('Missing root element');
}

const reactRoot = createRoot(root);
reactRoot.render(
  <main>
    <h1>CityLens</h1>
    <p>Каркас проекта. Карта, камеры и аналитика запланированы.</p>
  </main>,
);

if (new URLSearchParams(location.search).get('mode') === 'mock') {
  void showMockTelemetry();
}

async function showMockTelemetry() {
  function renderSample(text: string) {
    reactRoot.render(
      <main>
        <h1>CityLens</h1>
        <h2>Синтетическая телеметрия</h2>
        <pre>{text}</pre>
      </main>,
    );
  }

  renderSample('Загрузка…');
  try {
    const response = await fetch('/mock/telemetry');
    if (!response.ok) {
      throw new Error(`HTTP ${response.status}`);
    }
    const telemetry: unknown = await response.json();
    renderSample(JSON.stringify(telemetry, null, 2));
  } catch {
    renderSample('Пример недоступен. Запустите backend в режиме MOCK.');
  }
}
