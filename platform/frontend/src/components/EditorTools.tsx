import { useEffect, useRef, useState } from "react";

export type PixelPoint = { x: number; y: number };

export function useRuler(scope: string) {
  const [active, setActive] = useState(false);
  const [points, setPoints] = useState<PixelPoint[]>([]);
  const clear = () => setPoints([]);
  const deactivate = () => { clear(); setActive(false); };
  useEffect(() => { deactivate(); }, [scope]);
  return { active, setActive, points, clear, deactivate,
    add: (point: PixelPoint) => setPoints(old => old.length === 1 ? [...old, point] : [point]) };
}

export function useHistory<T>(scope: string) {
  const [past, setPast] = useState<T[]>([]);
  const [future, setFuture] = useState<T[]>([]);
  useEffect(() => { setPast([]); setFuture([]); }, [scope]);
  return { past, future, record(previous: T, direction?: "undo" | "redo") {
    if (direction === "undo") {
      setPast(rows => rows.slice(0, -1));
      setFuture(rows => [...rows, previous]);
    } else {
      setPast(rows => [...rows, previous]);
      setFuture(rows => direction === "redo" ? rows.slice(0, -1) : []);
    }
  }};
}

export function useEditorKeys(handler: (event: KeyboardEvent) => void) {
  useEffect(() => {
    const listen = (event: KeyboardEvent) => {
      if (event.repeat || (event.target instanceof Element &&
          event.target.closest("input,textarea,select,[contenteditable=true]"))) return;
      handler(event);
    };
    window.addEventListener("keydown", listen, true);
    return () => window.removeEventListener("keydown", listen, true);
  }, [handler]);
}

function shortcutLines(help: string): string[] {
  const base = [
    "Drag to pan",
    "Wheel to zoom",
    "Escape clears ruler",
  ];
  const extra = help
    .split(/[·•|]|\.(?=\s)/)
    .map((part) => part.trim())
    .filter(Boolean);
  return [...base, ...extra];
}

type Props = {
  ruler: ReturnType<typeof useRuler>; path?: string; bounds?: string; size?: string;
  undo?: () => void; redo?: () => void; editable: boolean; help: string;
  /** Render controls without an outer toolbar wrapper (for embedding in a shared chrome row). */
  inline?: boolean;
  /** Keep Shortcuts in this row. Dock layouts can render EditorShortcuts separately. */
  showShortcuts?: boolean;
};

export function EditorShortcuts({ help }: { help: string }) {
  const [showShortcuts, setShowShortcuts] = useState(false);
  const lines = shortcutLines(help);
  return (
    <div className="editor-tools editor-shortcuts dock-shortcuts-block">
      <div className="shortcuts-wrap">
        <button
          type="button"
          aria-expanded={showShortcuts}
          onClick={() => setShowShortcuts((open) => !open)}
        >
          Shortcuts
        </button>
        {showShortcuts && (
          <div className="shortcuts-popup" role="dialog" aria-label="Keyboard and mouse shortcuts">
            <ul>
              {lines.map((line) => <li key={line}>{line}</li>)}
            </ul>
          </div>
        )}
      </div>
    </div>
  );
}

export function EditorTools({ruler, path, bounds, size, undo, redo, editable, help, inline, showShortcuts = true}: Props) {
  const [copy, setCopy] = useState("");
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const toastTimer = useRef(0);
  useEffect(() => setCopy(""), [path]);
  useEffect(() => () => window.clearTimeout(toastTimer.current), []);
  const [a, b] = ruler.points;
  const length = a && b ? Math.hypot(a.x - b.x, a.y - b.y) : 0;
  const lines = shortcutLines(help);

  async function copyTileLink() {
    if (!path) return;
    try {
      await navigator.clipboard.writeText(path);
      setCopy("Tile link copied to clipboard");
      window.clearTimeout(toastTimer.current);
      toastTimer.current = window.setTimeout(() => setCopy(""), 2500);
    } catch {
      setCopy("Could not copy — select the link manually");
      window.clearTimeout(toastTimer.current);
      toastTimer.current = window.setTimeout(() => setCopy(""), 2500);
    }
  }

  const body = (
    <>
      <button aria-pressed={ruler.active} className={ruler.active ? "active" : ""}
        onClick={() => ruler.active ? ruler.deactivate() : ruler.setActive(true)}>Ruler</button>
      {ruler.active && !b && <span>{a ? "Click the endpoint" : "Click the first point"}</span>}
      {b && <output>{length.toFixed(1)} px</output>}
      {a && <button type="button" onClick={ruler.clear}>Clear ruler</button>}
      {size && <span>{size}</span>}
      {editable && <><button type="button" disabled={!undo} onClick={undo}>Undo</button><button type="button" disabled={!redo} onClick={redo}>Redo</button></>}
      <button
        type="button"
        className="tile-link-btn"
        title={bounds ? `${path || ""}\n${bounds}` : path}
        disabled={!path}
        onClick={() => void copyTileLink()}
      >
        Image location
      </button>
      {copy && <span className="copy-toast" role="status">{copy}</span>}
      {showShortcuts && (
        <div className="shortcuts-wrap">
          <button
            type="button"
            aria-expanded={shortcutsOpen}
            onClick={() => setShortcutsOpen((open) => !open)}
          >
            Shortcuts
          </button>
          {shortcutsOpen && (
            <div className="shortcuts-popup" role="dialog" aria-label="Keyboard and mouse shortcuts">
              <ul>
                {lines.map((line) => <li key={line}>{line}</li>)}
              </ul>
            </div>
          )}
        </div>
      )}
    </>
  );

  if (inline) return <div className="editor-tools editor-tools-inline">{body}</div>;
  return <div className="toolbar editor-tools">{body}</div>;
}
