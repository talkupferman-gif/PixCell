import { useEffect, useMemo, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import AnnotationCanvas, { ToolMode } from "../components/AnnotationCanvas";
import { api, uid, isGuest } from "../lib/api";
import { DetectorRuns, Overlay } from "../components/DetectorRuns";

import { EditorTools, useHistory, useRuler, useEditorKeys } from "../components/EditorTools";

type Box = { id: string; xyxy: number[]; target_xy?: number[]; deleted?: boolean };
type Tile = {
  id: string;
  col: number;
  row: number;
  x: number;
  y: number;
  width: number;
  height: number;
  complete: boolean;
  version: number;
  boxes: Box[];
  image_path?: string;
  plane_id: string;
};

/**
 * Tile picker + the original full-page box annotator (AnnotationCanvas).
 * Tile size / overlap come from the project (set at create time), not this page.
 */
export default function BoxTilesPage() {
  const { stackId } = useParams();
  const [search, setSearch] = useSearchParams();
  const [stack, setStack] = useState<any>(null);
  const [planeId, setPlaneId] = useState(search.get("plane") || "");
  const [tileSize, setTileSize] = useState(4096);
  const [overlap, setOverlap] = useState(512);
  const [tiles, setTiles] = useState<Tile[]>([]);
  const [guidance, setGuidance] = useState("");
  const [activeId, setActiveId] = useState<string | null>(search.get("tileId"));
  const [tile, setTile] = useState<Tile | null>(null);
  const [boxes, setBoxes] = useState<Box[]>([]);
  const [selected, setSelected] = useState("");
  const [editBox, setEditBox] = useState("");
  const [newRect, setNewRect] = useState<number[] | null>(null);
  const [tool, setTool] = useState<ToolMode>("select");
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");
  const [busy, setBusy] = useState(false);
  const [overlays, setOverlays] = useState<Overlay[]>([]);
  const [reviewing, setReviewing] = useState<Overlay | null>(null);
  const proposal = overlays.find(p => p.id === selected);
  const [online, setOnline] = useState(true);
  const [settingsReady, setSettingsReady] = useState(false);

  useEffect(() => {
    const sync = () => setOnline(navigator.onLine);
    window.addEventListener("online", sync);
    window.addEventListener("offline", sync);
    return () => {
      window.removeEventListener("online", sync);
      window.removeEventListener("offline", sync);
    };
  }, []);

  useEffect(() => {
    if (!stackId) return;
    setSettingsReady(false);
    api(`/api/stacks/${stackId}`)
      .then((s) => {
        setStack(s);
        setTileSize(Number(s.detector_tile_size) || 4096);
        setOverlap(Number(s.detector_overlap) || 512);
        if (!planeId && s.planes?.length) setPlaneId(s.planes[0].id);
        setSettingsReady(true);
      })
      .catch((e) => setError(String(e.message || e)));
  }, [stackId]);

  async function loadTiles(nextPlane = planeId) {
    if (!stackId || !nextPlane || !settingsReady) return;
    const res = await api<{ tiles: Tile[]; guidance: string }>(
      `/api/stacks/${stackId}/planes/${nextPlane}/detection-tiles?tile_size=${tileSize}&overlap=${overlap}`,
    );
    setTiles(res.tiles);
    setGuidance(res.guidance || "");
    const params: Record<string, string> = { plane: nextPlane };
    if (activeId) params.tileId = activeId;
    setSearch(params);
  }

  useEffect(() => {
    if (!settingsReady) return;
    loadTiles().catch((e) => setError(String(e.message || e)));
  }, [stackId, planeId, tileSize, overlap, settingsReady]);

  useEffect(() => {
    setOverlays([]);
    setReviewing(null);
    if (!activeId) {
      setTile(null);
      setBoxes([]);
      setSelected("");
      setNewRect(null);
      setEditBox("");
      setTool("select");
      return;
    }
    setSearch((prev) => {
      const next = new URLSearchParams(prev);
      next.set("tileId", activeId);
      return next;
    });
    api<Tile>(`/api/detection-tiles/${activeId}`)
      .then((t) => {
        setTile(t);
        setImagePath(t.image_path || "");
        setBoxes(t.boxes.filter((b) => !b.deleted));
        setSelected("");
        setNewRect(null);
        setEditBox("");
        setTool("select");
      })
      .catch((e) => setError(String(e.message || e)));
  }, [activeId]);

  const plane = useMemo(
    () => (stack?.planes || []).find((p: any) => p.id === (tile?.plane_id || planeId)),
    [stack, tile, planeId],
  );

  const ruler = useRuler(activeId || "");
  const history = useHistory<Box[]>((activeId || "") + String(tile?.complete));
  const [imagePath, setImagePath] = useState("");
  const editable = !!tile && !tile.complete && !isGuest();
  async function restore(direction:"undo"|"redo") {
    if (!editable || busy || !tile) return;
    const rows = direction === "undo" ? history.past : history.future;
    if (!rows.length) return;
    setBusy(true);
    try {
      await saveBoxes(rows[rows.length-1], tile.version, direction);
      setNewRect(null); setSelected(""); setReviewing(null); setEditBox(""); setTool("select");
      setStatus("Boxes saved");
    } catch (err:any) { setError(err.message); }
    finally { setBusy(false); }
  }
  useEditorKeys(event => {
    if (!activeId) return;
    if (event.key === "Escape") ruler.clear();
    if (event.ctrlKey && ["z","y"].includes(event.key.toLowerCase())) {
      event.preventDefault();
      void restore(event.key.toLowerCase() === "z" ? "undo" : "redo");
    }
  });

  const selectedBox = boxes.find((b) => b.id === selected);

  const gridMeta = useMemo(() => {
    const cols = tiles.reduce((m, t) => Math.max(m, t.col + 1), 0);
    const rows = tiles.reduce((m, t) => Math.max(m, t.row + 1), 0);
    const byKey = new Map(tiles.map((t) => [`${t.col},${t.row}`, t]));
    return { cols, rows, byKey };
  }, [tiles]);

  const completeCount = tiles.filter((t) => t.complete).length;
  const startedCount = tiles.filter((t) => !t.complete && (t.boxes?.length ?? 0) > 0).length;

  const canvasBoxes = useMemo(() => {
    if (!tile) return [];
    const listed = boxes.map((b) => ({
      id: b.id,
      xyxy: [b.xyxy[0] + tile.x, b.xyxy[1] + tile.y, b.xyxy[2] + tile.x, b.xyxy[3] + tile.y],
      target_xy: b.target_xy
        ? [b.target_xy[0] + tile.x, b.target_xy[1] + tile.y]
        : [
            tile.x + (b.xyxy[0] + b.xyxy[2]) / 2,
            tile.y + (b.xyxy[1] + b.xyxy[3]) / 2,
          ],
    }));
    if (newRect) {
      listed.push({ id: "draft", xyxy: newRect, target_xy: undefined as any, color: "#80ff80" } as any);
    }
    return listed;
  }, [boxes, tile, newRect]);

  async function saveBoxes(next: Box[], version: number, direction?: "undo" | "redo") {
    if (!tile) return tile;
    const saved = await api<Tile>(`/api/detection-tiles/${tile.id}/boxes`, {
      method: "PUT",
      body: JSON.stringify({ boxes: next, base_version: version }),
    });
    history.record(boxes, direction);
    setTile(saved);
    setBoxes(saved.boxes.filter((b) => !b.deleted));
    setTiles((prev) => prev.map((t) => (t.id === saved.id ? { ...t, ...saved } : t)));
    return saved;
  }

  function toLocal(xyxy: number[]) {
    if (!tile) return xyxy;
    return [xyxy[0] - tile.x, xyxy[1] - tile.y, xyxy[2] - tile.x, xyxy[3] - tile.y];
  }

  function toLocalPoint(point: number[]) {
    if (!tile) return point;
    return [point[0] - tile.x, point[1] - tile.y];
  }

  function clipToTile(xyxy: number[]) {
    if (!tile || !plane) return xyxy;
    return [
      Math.max(tile.x, Math.min(tile.x + tile.width, Math.floor(xyxy[0]))),
      Math.max(tile.y, Math.min(tile.y + tile.height, Math.floor(xyxy[1]))),
      Math.max(tile.x, Math.min(tile.x + tile.width, Math.ceil(xyxy[2]))),
      Math.max(tile.y, Math.min(tile.y + tile.height, Math.ceil(xyxy[3]))),
    ];
  }

  function rectDone(rect: number[]) {
    if (!tile || tile.complete || !plane) return;
    const clipped = clipToTile(rect);
    if (clipped[2] - clipped[0] < 8 || clipped[3] - clipped[1] < 8) return;
    setNewRect(clipped);
    setTool("point");
  }

  async function pointDone(point: number[]) {
    if (!tile || tile.complete) return;
    const localPoint = toLocalPoint(point);
    try {
      setBusy(true);
      setError("");
      if (reviewing && newRect) {
        await decide(reviewing,"accept",newRect,point);
        return;
      }
      if (newRect) {
        const localRect = toLocal(newRect);
        const id = editBox || uid();
        const next = editBox
          ? boxes.map((b) =>
              b.id === editBox
                ? { ...b, xyxy: localRect, target_xy: localPoint, deleted: false }
                : b,
            )
          : [...boxes, { id, xyxy: localRect, target_xy: localPoint }];
        const saved = await saveBoxes(next, tile.version);
        setSelected(id);
        setEditBox("");
        setNewRect(null);
        setTool("select");
        if (saved) setStatus("Box saved");
      } else if (selectedBox) {
        const next = boxes.map((b) =>
          b.id === selectedBox.id ? { ...b, target_xy: localPoint } : b,
        );
        await saveBoxes(next, tile.version);
        setTool("select");
      }
    } catch (e: any) {
      setError(e.message || String(e));
    } finally {
      setBusy(false);
    }
  }

  async function decide(p: Overlay, decision: string, bounds?: number[], soma?: number[]) {
    if (!tile) return;
    const result = await api(`/api/detection-tiles/${tile.id}/detector-runs/${p.run}/${p.proposal}`, {
      method:"POST",body:JSON.stringify({decision,bounds,soma,version:tile.version})
    });
    if (decision === "accept") history.record(boxes);
    setTile(result.tile);
    setBoxes(result.tile.boxes.filter((b:Box)=>!b.deleted));
    setNewRect(null);
    setReviewing(null);
    setSelected("");
    setTool("select");
    setStatus(decision==="accept"?"Proposal saved":"Proposal rejected");
  }

  async function modifyBox(id: string, bounds: number[], target: number[]) {
    if (!tile || tile.complete) return;
    try {
      setBusy(true);
      const next = boxes.map((b) =>
        b.id === id
          ? { ...b, xyxy: toLocal(bounds), target_xy: toLocalPoint(target) }
          : b,
      );
      await saveBoxes(next, tile.version);
    } catch (e: any) {
      setError(e.message || String(e));
    } finally {
      setBusy(false);
    }
  }

  async function deleteSelected(id: string) {
    if (!tile || !editable || busy) return;
    try {
      setBusy(true);
      const next = boxes.filter((b) => b.id !== id);
      await saveBoxes(next, tile.version);
      setSelected("");
    } catch (e: any) {
      setError(e.message || String(e));
    } finally {
      setBusy(false);
    }
  }

  async function markComplete() {
    if (!tile) return;
    setBusy(true);
    setError("");
    try {
      const res = await api<{ tile: Tile; exported_cell_sets: any[] }>(
        `/api/detection-tiles/${tile.id}/complete`,
        { method: "POST" },
      );
      setTile(res.tile);
      setTiles((prev) => prev.map((t) => (t.id === res.tile.id ? res.tile : t)));
      setStatus(
        res.exported_cell_sets.length
          ? `Complete. Exported ${res.exported_cell_sets.length} cell folders for Model 2.`
          : "Tile marked complete (no boxes to export).",
      );
    } catch (e: any) {
      setError(e.message || String(e));
    } finally {
      setBusy(false);
    }
  }

  async function reopen() {
    if (!tile) return;
    const saved = await api<Tile>(`/api/detection-tiles/${tile.id}/reopen`, { method: "POST" });
    setTile(saved);
    setTiles((prev) => prev.map((t) => (t.id === saved.id ? saved : t)));
  }

  if (!stack) return <p style={{ padding: "1rem" }}>{error || "Loading…"} {error && <Link to="/">Back to projects</Link>}</p>;

  if (tile && plane) {
    return (
      <div className="cascade-page image-first">
        <nav className="image-workspace-menu" aria-label="Workspace menu"><h1>Annotate Boxes</h1><span className="stack-context" title={stack.name} tabIndex={0}>{stack.name}</span>
          <button
            type="button"
            disabled={busy} onClick={() => {
              setActiveId(null);
              setTile(null);
            }}
          >
            ← All tiles
          </button>
          <Link to={`/projects/${stack.project_id}`}>Project</Link>
          <span>
            Tile {tile.col},{tile.row}
          </span>
          <span className="muted">{boxes.length} boxes</span>
          {!tile.complete ? (
            <button className="primary guest-hidden" disabled={busy} onClick={markComplete}>
              Mark complete{boxes.length ? " & export" : ""}
            </button>
          ) : (
            <button className="guest-hidden" type="button" onClick={reopen}>
              Reopen tile
            </button>
          )}
          <Link to={`/projects/${stack.project_id}/morphology`}>Morphology</Link>
          <span className="workspace-save-state">
            {!online ? "Offline" : busy ? "Saving…" : status || "Saved"}
          </span>
        </nav>

        {error && (
          <div className="status-pill bad" style={{ margin: "0.35rem 0.75rem" }}>
            {error}
          </div>
        )}

        <div className="cascade-main">
          {!isGuest() && <DetectorRuns key={tile.id} project={stack.project_id} tile={tile.id} version={tile.version} onOverlay={setOverlays} onError={setError}/>}
          {proposal && !proposal.id.startsWith("error/") && <div>{proposal.run && `Confidence ${proposal.score.toFixed(3)}`} {proposal.reviewed ?
            <button onClick={()=>setActiveId(proposal.owner)}>Open saved cell’s tile</button> : <>
            <button disabled={tile.complete||busy} onClick={()=>{setReviewing(proposal);setNewRect(proposal.xyxy);setTool("point");}}>Accept and mark soma</button>
            <button disabled={tile.complete||busy} onClick={()=>{setReviewing(proposal);setNewRect(null);setTool("box");}}>Redraw proposal</button>
            <button disabled={tile.complete||busy} onClick={()=>decide(proposal,"reject").catch(e=>setError(e.message))}>Reject</button></>}</div>}
          <div className="toolbar guest-hidden">
            <button
              type="button"
              className={!ruler.active && tool === "box" && !newRect ? "active" : ""}
              disabled={tile.complete || busy}
              onClick={() => {
                setReviewing(null);
                setEditBox("");
                ruler.setActive(false);
                setTool("box");
                setNewRect(null);
              }}
            >
              Draw box
            </button>
            <button
              type="button"
              className={!ruler.active && tool === "select" ? "active" : ""}
              onClick={() => {ruler.setActive(false); setTool("select");}}
            >
              Select / move
            </button>
            <button type="button" disabled={!selectedBox || busy || tile.complete} onClick={() => void deleteSelected(selected)}>
              Delete
            </button>
            <button
              type="button"
              disabled={!selectedBox || tile.complete}
              onClick={() => {
                if (!selectedBox || !tile) return;
                setEditBox(selectedBox.id);
                ruler.setActive(false);
                setTool("box");
                setNewRect(null);
              }}
            >
              Redraw
            </button>
            <button
              type="button"
              disabled={!selectedBox || tile.complete}
              className={!ruler.active && tool === "point" && !newRect ? "active" : ""}
              onClick={() => {ruler.setActive(false); setTool("point");}}
            >
              Move target point
            </button>
          </div>

          <EditorTools ruler={ruler} path={imagePath} bounds={"Origin (" + tile.x + ", " + tile.y + "), " + tile.width + " × " + tile.height + " px"}
            size={selectedBox ? "Box: " + (selectedBox.xyxy[2]-selectedBox.xyxy[0]) + " × " + (selectedBox.xyxy[3]-selectedBox.xyxy[1]) + " px" : ""}
            editable={editable} undo={!busy && history.past.length ? () => restore("undo") : undefined}
            redo={!busy && history.future.length ? () => restore("redo") : undefined}
            help="Right-click opposite box corners or Shift+drag in Draw box. Shift+drag a selected box to move or resize it. Ctrl+click deletes a box · Ctrl+Z / Ctrl+Y undo / redo."/>
          {newRect && <span className="target-hint">Right-click the target cell center</span>}

          <div className="cascade-view">
            <AnnotationCanvas
              key={tile.id}
              planeId={plane.id}
              width={plane.width}
              height={plane.height}
              levels={plane.levels || 1}
              editorControls measuring={ruler.active} rulerPoints={ruler.points} onMeasure={ruler.add}
              onDeleteAt={p => {
                const hits = boxes.filter(b => p.x-tile.x >= b.xyxy[0] && p.x-tile.x <= b.xyxy[2] &&
                  p.y-tile.y >= b.xyxy[1] && p.y-tile.y <= b.xyxy[3]);
                const hit = hits.find(b => b.id === selected) || hits[hits.length-1];
                if (hit) void deleteSelected(hit.id);
              }}
              mode={tool}
              readOnly={isGuest() || busy || tile.complete}
              cells={[]}
              selectedIds={[]}
              showMasks={false}
              showOutlines={false}
              fillOpacity={0.3}
              boxes={[...canvasBoxes,...overlays]}
              selectedBoxId={selected}
              quickBoxes={tool!=="point"}
              region={{ x: tile.x, y: tile.y, width: tile.width, height: tile.height }}
              onBoxDrawStart={() => {
                setNewRect(null);
                if (tool !== "box") setEditBox("");
                setSelected("");
                ruler.setActive(false);
                setTool("box");
              }}
              onBoxSelect={(id) => {
                if (id === "draft") return;
                setSelected(id);
                setReviewing(null);
                setTool("select");
              }}
              onBoxChange={(id, bounds, target) => {
                const p=overlays.find(row=>row.id===id);
                if(p){if(!p.reviewed){setReviewing(p);setNewRect(bounds);setTool("point");}return;}
                if (id === "draft") return;
                modifyBox(id, bounds, target);
              }}
              onBoxComplete={rectDone}
              onPoint={(p) => {
                pointDone(p).catch((e) => setError(String(e.message || e)));
              }}
              onSelect={() => {}}
              onLoopComplete={() => {}}
              onBranchComplete={() => {}}
            />
          </div>
        </div>
      </div>
    );
  }

  const pct = tiles.length ? Math.round((100 * completeCount) / tiles.length) : 0;

  return (
    <div className="tiles-page">
      <header className="tiles-page-header">
        <div>
          <Link to={`/projects/${stack.project_id}`}>← Project</Link>
          <h1>Box tiles · {stack.name}</h1>
          <details><summary>Tile grid details</summary><p>{tileSize}px tiles · {overlap}px overlap. {guidance}</p></details>
        </div>
        <div className="tiles-progress" aria-label="Annotation progress">
          <div className="tiles-progress-bar">
            <span style={{ width: `${pct}%` }} />
          </div>
          <div className="tiles-progress-meta">
            <strong>
              {completeCount}/{tiles.length}
            </strong>{" "}
            complete
            {startedCount ? <span className="muted"> · {startedCount} started</span> : null}
          </div>
        </div>
      </header>

      {error && <div className="status-pill bad">{error}</div>}

      <div className="tiles-plane-bar" role="tablist" aria-label="Focal plane">
        {(stack.planes || []).map((p: any) => (
          <button
            key={p.id}
            type="button"
            role="tab"
            aria-selected={p.id === planeId}
            className={p.id === planeId ? "active" : ""}
            onClick={() => setPlaneId(p.id)}
          >
            {p.filename || p.id.slice(0, 8)}
            {p.z_um != null ? ` · z=${p.z_um}` : ""}
          </button>
        ))}
      </div>

      <section className="tiles-board-wrap">
        {gridMeta.cols > 0 && gridMeta.rows > 0 ? (
          <div
            className="tiles-board"
            style={{
              gridTemplateColumns: `repeat(${gridMeta.cols}, minmax(88px, 1fr))`,
            }}
          >
            {Array.from({ length: gridMeta.rows }, (_, row) =>
              Array.from({ length: gridMeta.cols }, (_, col) => {
                const t = gridMeta.byKey.get(`${col},${row}`);
                if (!t) {
                  return <div key={`${col}-${row}`} className="tile-cell empty" />;
                }
                const nBoxes = t.boxes?.filter((b) => !b.deleted).length ?? 0;
                const state = t.complete ? "complete" : nBoxes > 0 ? "started" : "todo";
                return (
                  <button
                    key={t.id}
                    type="button"
                    className={`tile-cell ${state}`}
                    onClick={() => setActiveId(t.id)}
                  >
                    <span className="tile-cell-coord">
                      {t.col},{t.row}
                    </span>
                    <span className="tile-cell-stat">
                      {t.complete ? "Done" : nBoxes ? `${nBoxes} box${nBoxes === 1 ? "" : "es"}` : "Open"}
                    </span>
                  </button>
                );
              }),
            )}
          </div>
        ) : (
          <p className="muted">No tiles for this plane yet.</p>
        )}
        <div className="tiles-legend">
          <span>
            <i className="swatch todo" /> To do
          </span>
          <span>
            <i className="swatch started" /> Started
          </span>
          <span>
            <i className="swatch complete" /> Complete
          </span>
        </div>
      </section>
    </div>
  );
}
