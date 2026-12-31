import { useCallback, useEffect, useRef, useState } from "react";
import { api, isGuest, uid } from "../lib/api";
import { npyMaskObjectUrl } from "../lib/npyMask";

type Version = { id: number; time: string; author: string; active: boolean };
type History = { versions: Version[]; undo: boolean; redo: boolean; generation: number };
type Review = {
  working_token: string;
  dirty: boolean;
  planes: { id: string; filename: string; width: number; height: number }[];
  masks: { id: string; plane_id: string; x: number; y: number; width: number; height: number }[];
  boxes: { plane_id: string; boxes: { id: string; xyxy: number[]; deleted?: boolean }[] }[];
};

function SavedPlane({ review, endpoint }: { review: Review; endpoint: string }) {
  const [planeId, setPlaneId] = useState(review.planes[0]?.id);
  const [urls, setUrls] = useState<Record<string, string>>({});
  const plane = review.planes.find(row => row.id === planeId);
  useEffect(() => {
    let active = true;
    const objects: string[] = [];
    setUrls({});
    for (const mask of review.masks.filter(row => row.plane_id === planeId)) {
      void api<Response>(endpoint + "/masks/" + mask.id)
        .then(response => response.arrayBuffer())
        .then(buffer => npyMaskObjectUrl(buffer))
        .then(url => {
          if (!active) {
            URL.revokeObjectURL(url);
            return;
          }
          objects.push(url);
          setUrls(previous => ({...previous, [mask.id]: url}));
        }).catch(() => {});
    }
    return () => { active = false; objects.forEach(URL.revokeObjectURL); };
  }, [endpoint, planeId, review]);
  if (!plane) return null;
  return <div>
    <label>Plane <select value={planeId} onChange={event => setPlaneId(event.target.value)}>
      {review.planes.map(row => <option key={row.id} value={row.id}>{row.filename || row.id}</option>)}
    </select></label>
    <svg aria-label="Saved annotations" viewBox={`0 0 ${plane.width || 1} ${plane.height || 1}`}
      className="history-preview"
      style={{height: 240, maxWidth: "100%", background: "#000"}}>
      {review.masks.filter(row => row.plane_id === planeId && urls[row.id]).map(row =>
        <image key={row.id} href={urls[row.id]} x={row.x} y={row.y} width={row.width} height={row.height}/>)}
      {review.boxes.filter(row => row.plane_id === planeId).flatMap(row => row.boxes.filter(box => !box.deleted)).map(box =>
        <rect key={box.id} x={box.xyxy[0]} y={box.xyxy[1]} width={box.xyxy[2] - box.xyxy[0]}
          height={box.xyxy[3] - box.xyxy[1]} fill="none" stroke="#7dcea0" vectorEffect="non-scaling-stroke"/>)}
    </svg>
  </div>;
}

export default function StackHistory({ stackId, compact }: { stackId: string; compact?: boolean }) {
  const base = "/api/stacks/" + encodeURIComponent(stackId) + "/versions";
  const [history, setHistory] = useState<History>();
  const [show, setShow] = useState(false);
  const [selection, setSelection] = useState<{version: Version; review: Review}>();
  const [status, setStatus] = useState("");
  const busy = useRef(false);
  const generation = useRef<number>();
  const saveId = useRef<string>();
  const refresh = useCallback(async () => {
    const value = await api<History>(base);
    if (generation.current !== undefined && generation.current !== value.generation) window.location.reload();
    generation.current = value.generation;
    setHistory(value);
  }, [base]);

  useEffect(() => {
    if (isGuest()) return;
    const update = () => { void refresh().catch(e => setStatus(e.message)); };
    update();
    const timer = window.setInterval(update, 5000);
    window.addEventListener("pixcell-edit", update);
    return () => { window.clearInterval(timer); window.removeEventListener("pixcell-edit", update); };
  }, [refresh]);

  const submit = useCallback(async (suffix: string, body?: object) => {
    if (busy.current) return;
    busy.current = true;
    try {
      if (!suffix) {
        saveId.current ||= uid();
        const result = await api(base, {method: "POST", body: JSON.stringify({operation_id: saveId.current})});
        saveId.current = undefined;
        setStatus(`Saved by ${result.author} at ${new Date(result.time).toLocaleTimeString()}`);
        await refresh();
      } else {
        await api(base + suffix, {method: "POST", body: body ? JSON.stringify(body) : undefined});
        window.location.reload();
      }
    } catch (error) {
      setStatus(error instanceof Error ? error.message : String(error));
    } finally {
      busy.current = false;
    }
  }, [base, refresh]);

  useEffect(() => {
    if (isGuest()) return;
    function key(event: KeyboardEvent) {
      const k = event.key.toLowerCase();
      if (!(event.ctrlKey || event.metaKey) || event.altKey || !["s", "y", "z"].includes(k)) return;
      if (k !== "s" && (event.target as HTMLElement)?.closest("input,textarea,[contenteditable=true]")) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      void submit(k === "s" ? "" : k === "y" || event.shiftKey ? "/redo" : "/undo");
    }
    window.addEventListener("keydown", key, true);
    return () => window.removeEventListener("keydown", key, true);
  }, [submit]);

  if (isGuest()) return null;
  return <section className="stack-history" aria-label="Stack history">
    {!compact && <button onClick={() => submit("")}>Save stack</button>}
    <button disabled={!history?.undo} onClick={() => submit("/undo")}>Undo</button>
    <button disabled={!history?.redo} onClick={() => submit("/redo")}>Redo</button>
    {!compact && <button aria-expanded={show} onClick={() => { setShow(!show); setSelection(undefined); }}>Version history</button>}
    <span role="status">{status}</span>
    {!compact && show && <div>
      {history?.versions.map(version => <button key={version.id} onClick={async () => {
        try { setSelection({version, review: await api<Review>(base + "/" + version.id)}); }
        catch (error) { setStatus(String(error)); }
      }}>{new Date(version.time).toLocaleString()} · {version.author}{version.active ? "" : " · Later version"}</button>)}
      {selection && <div>
        <SavedPlane key={selection.version.id} review={selection.review} endpoint={base + "/" + selection.version.id}/>
        {selection.review.dirty && <button onClick={() => submit("/" + selection.version.id + "/restore", {
          working_token: selection.review.working_token, working: "save",
        })}>Save working edits and restore</button>}
        <button onClick={() => submit("/" + selection.version.id + "/restore", {
          working_token: selection.review.working_token, working: "discard",
        })}>{selection.review.dirty ? "Discard working edits and restore" : "Restore version"}</button>
        <button onClick={() => setSelection(undefined)}>Cancel</button>
      </div>}
    </div>}
  </section>;
}
