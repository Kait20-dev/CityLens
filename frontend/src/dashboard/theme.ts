import { useRef, useState } from "react";
export type Theme = "dark" | "light";
export function useTheme() {
  const [theme, setTheme] = useState<Theme>(() =>
    document.documentElement.dataset.theme === "light" ? "light" : "dark",
  );
  const switching = useRef(false);
  async function toggleTheme() {
    if (switching.current) return;
    const next: Theme =
      document.documentElement.dataset.theme === "light" ? "dark" : "light";
    const apply = () => {
      document.documentElement.dataset.theme = next;
      setTheme(next);
      try {
        localStorage.setItem("citylens-theme", next);
      } catch {
        /* Persistence is optional. */
      }
      window.dispatchEvent(new Event("citylens-theme"));
    };
    if (
      !document.startViewTransition ||
      matchMedia("(prefers-reduced-motion: reduce)").matches
    ) {
      apply();
      return;
    }
    switching.current = true;
    const transition = document.startViewTransition(apply);
    try {
      await transition.finished;
    } catch {
      if (document.documentElement.dataset.theme !== next) apply();
    } finally {
      switching.current = false;
    }
  }
  return { theme, toggleTheme };
}
