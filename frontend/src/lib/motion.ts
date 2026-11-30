/** True when the visitor asked the system for less motion (checked once; no listener). */
export function prefersReducedMotion(): boolean {
  // Missing in some embedded browsers and in jsdom.
  if (!("matchMedia" in window) || typeof window.matchMedia !== "function") {
    return false;
  }
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

/** Scroll a section of the page into view without touching the router's URL. */
export function scrollToSection(id: string) {
  document
    .getElementById(id)
    ?.scrollIntoView({ behavior: prefersReducedMotion() ? "auto" : "smooth", block: "start" });
}
