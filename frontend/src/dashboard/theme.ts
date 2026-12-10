import { useState } from "react";
export type Theme = "dark" | "light";
export function useTheme() {
  const [theme, setTheme] = useState<Theme>(() =>
    document.documentElement.dataset.theme === "light" ? "light" : "dark",
  );
  function toggleTheme() {
    const next: Theme = theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    setTheme(next);
    try {
      localStorage.setItem("citylens-theme", next);
    } catch {
      /* Storage may be disabled in private sessions. */
    }
    window.dispatchEvent(new Event("citylens-theme"));
  }
  return { theme, toggleTheme };
}
