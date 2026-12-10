// Apply the saved theme before rendering to avoid a dark flash on reload.
try {
  document.documentElement.dataset.theme = localStorage.getItem('citylens-theme') === 'light' ? 'light' : 'dark';
} catch {
  document.documentElement.dataset.theme = 'dark';
}
