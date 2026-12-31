import { ReactNode, useEffect, useRef, useState } from "react";

const STORAGE_KEY = "pixcell-viewer-dock-width";
const DEFAULT_WIDTH = 248;
const MIN_WIDTH = 180;
const MAX_WIDTH = 420;

function clampWidth(value: number): number {
  return Math.min(MAX_WIDTH, Math.max(MIN_WIDTH, Math.round(value)));
}

function readStoredWidth(): number {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return DEFAULT_WIDTH;
    const parsed = Number(raw);
    return Number.isFinite(parsed) ? clampWidth(parsed) : DEFAULT_WIDTH;
  } catch {
    return DEFAULT_WIDTH;
  }
}

function persistWidth(width: number) {
  try {
    localStorage.setItem(STORAGE_KEY, String(width));
  } catch {
    /* ignore quota / private-mode failures */
  }
}

function notifyCanvasResize() {
  window.dispatchEvent(new Event("resize"));
}

export default function ViewerDock({ children }: { children: ReactNode }) {
  const [width, setWidth] = useState(readStoredWidth);
  const drag = useRef<{ startX: number; startWidth: number } | null>(null);

  useEffect(() => {
    document.documentElement.style.setProperty("--viewer-dock-width", `${width}px`);
    notifyCanvasResize();
  }, [width]);

  useEffect(() => {
    const onMove = (event: PointerEvent | MouseEvent) => {
      if (!drag.current) return;
      setWidth(clampWidth(drag.current.startWidth + (event.clientX - drag.current.startX)));
    };
    const onUp = () => {
      if (!drag.current) return;
      drag.current = null;
      document.body.classList.remove("viewer-dock-resizing");
      setWidth((current) => {
        persistWidth(current);
        return current;
      });
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onUp);
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
    return () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onUp);
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
    };
  }, []);

  return (
    <aside className="viewer-dock" style={{ width, flexBasis: width }}>
      {children}
      <button
        type="button"
        className="viewer-dock-handle"
        aria-label="Resize side panel"
        title="Drag to resize the side panel. Double-click to reset."
        onPointerDown={(event) => {
          event.preventDefault();
          drag.current = { startX: event.clientX, startWidth: width };
          document.body.classList.add("viewer-dock-resizing");
        }}
        onMouseDown={(event) => {
          event.preventDefault();
          drag.current = { startX: event.clientX, startWidth: width };
          document.body.classList.add("viewer-dock-resizing");
        }}
        onDoubleClick={() => {
          setWidth(DEFAULT_WIDTH);
          persistWidth(DEFAULT_WIDTH);
        }}
      />
    </aside>
  );
}
