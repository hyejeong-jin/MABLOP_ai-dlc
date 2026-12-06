// Reveal text progressively, like a chat assistant typing. Only text that arrives while the user is
// watching animates; history loaded from the server is shown at once. Respects reduced motion and
// is off under the test runner so assertions see the final text.
import { useEffect, useRef, useState } from "react";

const TARGET_MS = 2600; // a whole reply finishes in about this long, however long it is
const MIN_CHARS_PER_FRAME = 2;

function typingDisabled(): boolean {
  if (import.meta.env.MODE === "test") return true;
  return typeof window !== "undefined" && typeof window.matchMedia === "function"
    && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

/** Returns [shownText, isTyping]. When `animate` is false the full text is returned immediately. */
export function useTypewriter(text: string, animate: boolean): [string, boolean] {
  const [shown, setShown] = useState(animate && !typingDisabled() ? "" : text);
  const frame = useRef<number | null>(null);

  useEffect(() => {
    if (!animate || typingDisabled()) {
      setShown(text);
      return;
    }
    const chars = Array.from(text); // keep surrogate pairs (emoji) intact
    const perFrame = Math.max(MIN_CHARS_PER_FRAME, Math.ceil(chars.length / (TARGET_MS / 16)));
    let i = 0;
    setShown("");
    const tick = () => {
      i = Math.min(chars.length, i + perFrame);
      setShown(chars.slice(0, i).join(""));
      if (i < chars.length) frame.current = requestAnimationFrame(tick);
    };
    frame.current = requestAnimationFrame(tick);
    return () => {
      if (frame.current !== null) cancelAnimationFrame(frame.current);
    };
  }, [text, animate]);

  return [shown, animate && shown.length < text.length];
}