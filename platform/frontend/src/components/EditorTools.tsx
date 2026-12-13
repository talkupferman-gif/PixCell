import { useEffect, useState } from "react";

export type PixelPoint = { x: number; y: number };

export function useRuler(scope: string) {
  const [active, setActive] = useState(false);
  const [points, setPoints] = useState<PixelPoint[]>([]);
  const clear = () => setPoints([]);
  const deactivate = () => { clear(); setActive(false); };
  useEffect(() => { deactivate(); }, [scope]);
  useEffect(() => {
    if (points.length < 2) return;
    // Keep the measurement readout briefly, then remove the overlay so it does not stick.
    const timer = window.setTimeout(() => deactivate(), 1200);
    return () => window.clearTimeout(timer);
  }, [points]);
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
    window.addEventListener("keydown", listen);
    return () => window.removeEventListener("keydown", listen);
  }, [handler]);
}

type Props = {
  ruler: ReturnType<typeof useRuler>; path?: string; bounds?: string; size?: string;
  undo?: () => void; redo?: () => void; editable: boolean; help: string;
};
export function EditorTools({ruler, path, bounds, size, undo, redo, editable, help}: Props) {
  const [copy, setCopy] = useState("");
  useEffect(() => setCopy(""), [path]);
  const [a, b] = ruler.points;
  const dx = a && b ? Math.abs(a.x-b.x) : 0;
  const dy = a && b ? Math.abs(a.y-b.y) : 0;
  return <div className="toolbar editor-tools">
    <button aria-pressed={ruler.active} className={ruler.active ? "active" : ""}
      onClick={() => ruler.active ? ruler.deactivate() : ruler.setActive(true)}>Ruler</button>
    {ruler.active && !b && <span>{a ? "Click the endpoint" : "Click the first point"}</span>}
    {b && <output>{Math.hypot(dx, dy).toFixed(1)} px · horizontal {dx.toFixed(1)} px · vertical {dy.toFixed(1)} px</output>}
    {a && <button onClick={ruler.clear}>Clear ruler</button>}
    {size && <span>{size}</span>}
    {editable && <><button disabled={!undo} onClick={undo}>Undo</button><button disabled={!redo} onClick={redo}>Redo</button></>}
    <details><summary>Image location</summary><code>{path || "Location unavailable"}</code> {bounds}
      {path && <button onClick={async () => {
        try { await navigator.clipboard.writeText(path); setCopy("Copied"); }
        catch { setCopy("Select the path to copy it"); }
      }}>Copy path</button>} <span role="status">{copy}</span></details>
    <details><summary>Shortcuts</summary>Drag to pan · wheel to zoom · Escape clears ruler. {help}</details>
  </div>;
}
