import StackHistory from "../components/StackHistory";
import { FormEvent, useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import AnnotationCanvas, { ToolMode } from "../components/AnnotationCanvas";
import { api, getToken, isGuest } from "../lib/api";

import { EditorTools, useHistory, useRuler, useEditorKeys } from "../components/EditorTools";
import ViewerDock from "../components/ViewerDock";
import { Part2CellModels } from "../components/Part2CellModels";

type CellSet = {
  source_stack_id?: string;
  source_file: string;
  path: string;
  meta?: {planes: Record<string,string>};
  id: string;
  label: string;
  stack_name?: string;
  tile_xy?: number[];
  source: string;
  complete: boolean;
  plane_count: number;
  crop_size: number;
  planes: string[];
  masks?: Record<string, boolean>;
  has_mask?: boolean;
  quality_rating?: number | null;
  updated_at?: string;
};

/**
 * Cell-folder picker + the same AnnotationCanvas mask UX used in Cascade/Workspace:
 * left-drag pan, scroll zoom, right-click closed loops for draw/erase.
 */
const natural = new Intl.Collator(undefined, {numeric:true, sensitivity:"base"}).compare;

function groupCellsByStackAndTile(cells: CellSet[]) {
  const stacks = new Map<string, { key: string; title: string; cells: CellSet[]; tiles: Map<string, { key: string; title: string; cells: CellSet[] }> }>();
  for (const cell of cells) {
    const stackKey = cell.source_stack_id || cell.stack_name || cell.source_file || "imported";
    const stackTitle = cell.stack_name || (cell.source_file ? cell.source_file.split(/[/\\]/).pop() || cell.source_file : "Imported cells");
    let stack = stacks.get(stackKey);
    if (!stack) {
      stack = { key: stackKey, title: stackTitle, cells: [], tiles: new Map() };
      stacks.set(stackKey, stack);
    }
    stack.cells.push(cell);
    const tileKey = cell.tile_xy ? `${cell.tile_xy[0]},${cell.tile_xy[1]}` : cell.source_file || "no-tile";
    const tileTitle = cell.tile_xy ? `Tile ${cell.tile_xy[0]}, ${cell.tile_xy[1]}` : "No Part-1 tile";
    let tile = stack.tiles.get(tileKey);
    if (!tile) {
      tile = { key: tileKey, title: tileTitle, cells: [] };
      stack.tiles.set(tileKey, tile);
    }
    tile.cells.push(cell);
  }
  return Array.from(stacks.values())
    .sort((a, b) => natural(a.title, b.title))
    .map(stack => ({
      ...stack,
      tiles: Array.from(stack.tiles.values()).sort((a, b) => natural(a.title, b.title)),
    }));
}

/** Same walk order as the cell-folder picker: stack, tile, unfinished then completed. */
function orderedCells(cells: CellSet[]): CellSet[] {
  return groupCellsByStackAndTile(cells).flatMap((stack) =>
    stack.tiles.flatMap((tile) =>
      [false, true].flatMap((done) =>
        tile.cells
          .filter((c) => c.complete === done)
          .sort((a, b) => natural(a.label, b.label) || natural(a.id, b.id)),
      ),
    ),
  );
}

export default function MorphologyPage() {
  const { projectId } = useParams();
  const [search, setSearch] = useSearchParams();
  const activeId = search.get("cell");
  const setActiveId = (id: string | null) => setSearch(id ? {cell:id} : {});
  const [cells, setCells] = useState<CellSet[]>([]);
  const [cell, setCell] = useState<CellSet | null>(null);
  const [planeKey, setPlaneKey] = useState("000");
  const [tool, setTool] = useState<ToolMode>("draw");
  const [importPath, setImportPath] = useState("");
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");
  const [busy, setBusy] = useState(false);
  const [imageScope, setImageScope] = useState("");
  const [imageUrl, setImageUrl] = useState("");
  const [maskUrl, setMaskUrl] = useState("");
  const [maskRev, setMaskRev] = useState(0);
  const [showMask, setShowMask] = useState(true);
  const [proposalUrl, setProposalUrl] = useState("");

  async function refreshList() {
    const rows = await api<CellSet[]>(`/api/projects/${projectId}/cell-sets`);
    setCells(rows);
  }

  useEffect(() => {
    if (!projectId) return;
    refreshList().catch((e) => setError(String(e.message || e)));
  }, [projectId, activeId]);

  const ordered = useMemo(() => orderedCells(cells), [cells]);
  const cellIndex = ordered.findIndex((c) => c.id === activeId);
  const prevCell = cellIndex > 0 ? ordered[cellIndex - 1] : null;
  const nextCell = cellIndex >= 0 && cellIndex < ordered.length - 1 ? ordered[cellIndex + 1] : null;

  const scope = [activeId, planeKey].join("/");
  const history = useHistory<string>(scope + String(cell?.complete));
  const ruler = useRuler(scope);
  const [area, setArea] = useState(0);
  const [loaded, setLoaded] = useState({scope:"", revision:""});
  const expected = useRef<{scope:string; revision:string} | null>(null);
  useEffect(() => { expected.current = null; }, [scope]);
  const editable = !!cell && !cell.complete && !isGuest();
  const ready = editable && !busy && loaded.scope === scope;
  const cropReady = !!cell && cell.id === activeId && imageScope === scope && !!imageUrl;
  const navLocked = busy || !cropReady;
  async function changeMask(body: Record<string, unknown>, direction?: "undo" | "redo") {
    if (!ready) return;
    setBusy(true);
    setError("");
    try {
      const saved = await api('/api/cell-sets/' + activeId + '/mask', { method:"POST",
        body:JSON.stringify({...body, plane_key:planeKey, base_revision:loaded.revision}) });
      expected.current = {scope, revision:saved.revision};
      history.record(saved.previous, direction);
      setLoaded({scope:"", revision:""});
      setMaskRev(n => n+1);
      setStatus("Mask saved");
    } catch (err: any) { setError(err.message); }
    finally { setBusy(false); }
  }
  const undo = ready && history.past.length ? () => changeMask({mode:"restore", snapshot:history.past[history.past.length-1]}, "undo") : undefined;
  const redo = ready && history.future.length ? () => changeMask({mode:"restore", snapshot:history.future[history.future.length-1]}, "redo") : undefined;
  useEditorKeys(event => {
    if (!activeId) return;
    const key = event.key.toLowerCase();
    if (event.ctrlKey && ["z","y"].includes(key)) {
      event.preventDefault();
      (key === "z" ? undo : redo)?.();
    } else if (!event.ctrlKey && !event.metaKey && !event.altKey) {
      if (key === "escape") ruler.deactivate();
      if (key === "x") setShowMask(v => !v);
      if (ready && (key === "d" || key === "e")) {
        ruler.deactivate();
        setTool(key === "d" ? "draw" : "erase");
      }
      if (!isGuest() && !busy && /^[0-5]$/.test(event.key)) {
        event.preventDefault();
        void setQuality(Number(event.key));
      }
      if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
        event.preventDefault();
        event.stopImmediatePropagation();
        if (event.key === "ArrowLeft" && !navLocked && prevCell) setActiveId(prevCell.id);
        if (event.key === "ArrowRight" && !navLocked && nextCell) setActiveId(nextCell.id);
      }
    }
  });

  useEffect(() => {
    if (!activeId) {
      setCell(null);
      setImageUrl("");
      setMaskUrl("");
      setTool("draw");
      setShowMask(true);
      return;
    }
    let canceled = false;
    api<CellSet>(`/api/cell-sets/${activeId}`)
      .then((c) => {
        if (canceled) return;
        setCell(c);
        const planes: string[] = c.planes?.length ? c.planes : ["000"];
        setPlaneKey((prev) => (planes.includes(prev) ? prev : planes.includes("000") ? "000" : planes[0]));
      })
      .catch((e) => setError(String(e.message || e)));
    return () => { canceled = true; };
  }, [activeId]);

  // Load the cell image only when the cell/plane changes (keep viewport stable).
  useEffect(() => {
    if (!activeId || !planeKey) return;
    let revoked = "";
    let canceled = false;
    (async () => {
      const imgRes = await fetch(`/api/cell-sets/${activeId}/image/${planeKey}`, {
        headers: { Authorization: `Bearer ${getToken()}` },
      });
      if (!imgRes.ok) throw new Error(await imgRes.text());
      const img = URL.createObjectURL(await imgRes.blob());
      revoked = img;
      if (canceled) {
        URL.revokeObjectURL(img);
        return;
      }
      setImageScope(scope);
      setImageUrl(img);
    })().catch((e) => {
      if (!canceled) setError(String(e.message || e));
    });
    return () => {
      canceled = true;
      if (revoked) URL.revokeObjectURL(revoked);
    };
  }, [activeId, planeKey]);

  // Reload mask overlay after each save (or when switching planes).
  useEffect(() => {
    if (!activeId || !planeKey) return;
    let canceled = false;
    let created = "";
    (async () => {
      const maskRes = await fetch(`/api/cell-sets/${activeId}/mask/${planeKey}`, {
        headers: { Authorization: `Bearer ${getToken()}` },
      });
      if (canceled) return;
      if (!maskRes.ok && maskRes.status !== 404) throw new Error("Could not load mask");
      const revision = maskRes.ok ? maskRes.headers.get("X-Mask-Revision") : "empty";
      if (expected.current?.scope === scope && expected.current.revision !== revision)
        throw new Error("Mask changed in another session. Reload before editing.");
      if (maskRes.ok) {
        const mask = URL.createObjectURL(await maskRes.blob());
        if (canceled) { URL.revokeObjectURL(mask); return; }
        setLoaded({scope, revision:maskRes.headers.get("X-Mask-Revision") || ""});
        created = mask;
        setMaskUrl((prev) => {
          if (prev) URL.revokeObjectURL(prev);
          return mask;
        });
      } else {
        setArea(0);
        setLoaded({scope, revision:"empty"});
        setMaskUrl((prev) => {
          if (prev) URL.revokeObjectURL(prev);
          return "";
        });
      }
    })().catch((e) => {
      if (!canceled) setError(String(e.message || e));
    });
    return () => {
      canceled = true;
      // Keep the latest blob alive for the canvas; revoke only if this run's URL never became state.
      // Previous URLs are revoked when replaced above.
      void created;
    };
  }, [activeId, planeKey, maskRev]);

  const canvasCells = useMemo(() => {
    if (!activeId || !cell) return [];
    const size = cell.crop_size || 256;
    const rows = [];
    if (maskUrl) {
      rows.push({
        id: activeId,
        color: "#ff4dad",
        mask: {
          x: 0,
          y: 0,
          width: size,
          height: size,
          suggestion_url: maskUrl,
          revision: `${maskRev}`,
          mask_path: "",
        },
      });
    }
    if (proposalUrl) {
      rows.push({
        id: `${activeId}:proposal`,
        color: "#ffab40",
        mask: {
          x: 0,
          y: 0,
          width: size,
          height: size,
          suggestion_url: proposalUrl,
          revision: proposalUrl,
          mask_path: "",
        },
      });
    }
    return rows;
  }, [activeId, maskUrl, maskRev, cell, proposalUrl]);

  async function onLoopComplete(points: { x: number; y: number }[]) {
    if (tool === "draw" || tool === "erase")
      await changeMask({mode:tool, points:points.map(p => [p.x,p.y]), closed:true, brush:1});
  }

  async function markComplete() {
    if (!activeId) return;
    setBusy(true);
    try {
      const saved = await api<CellSet>(`/api/cell-sets/${activeId}/complete`, { method: "POST" });
      setCell(prev => prev ? {...prev, ...saved} : saved);
      setCells((prev) => prev.map((c) => (c.id === saved.id ? { ...c, ...saved } : c)));
      setStatus("Cell marked complete for Model 2 training");
    } catch (e: any) {
      setError(e.message || String(e));
    } finally {
      setBusy(false);
    }
  }

  async function reopen() {
    if (!activeId) return;
    const saved = await api<CellSet>(`/api/cell-sets/${activeId}/reopen`, { method: "POST" });
    setCell(prev => prev ? {...prev, ...saved} : saved);
    setCells((prev) => prev.map((c) => (c.id === saved.id ? { ...c, ...saved } : c)));
  }

  async function setQuality(rating: number) {
    if (!activeId) return;
    setBusy(true);
    setError("");
    try {
      const saved = await api<CellSet>(`/api/cell-sets/${activeId}/quality`, {
        method: "POST",
        body: JSON.stringify({ rating }),
      });
      setCell(prev => prev ? {...prev, ...saved} : saved);
      setCells((prev) => prev.map((c) => (c.id === saved.id ? { ...c, quality_rating: saved.quality_rating } : c)));
      setStatus(`Quality rating set to ${rating}`);
    } catch (e: any) {
      setError(e.message || String(e));
    } finally {
      setBusy(false);
    }
  }

  async function doImport(e: FormEvent) {
    e.preventDefault();
    setError("");
    try {
      const row = await api<CellSet>(`/api/projects/${projectId}/cell-sets/import`, {
        method: "POST",
        body: JSON.stringify({ path: importPath }),
      });
      await refreshList();
      setActiveId(row.id);
      setStatus("Imported cell folder");
    } catch (err: any) {
      setError(err.message || String(err));
    }
  }

  if (cell?.id === activeId && cell && imageScope === scope && imageUrl) {
    const size = cell.crop_size || 256;
    const planes = cell.planes?.length ? cell.planes : ["000"];
    return (
      <div className="cascade-page image-first">
        <ViewerDock>
        {cell.source_stack_id && <StackHistory key={cell.source_stack_id} stackId={cell.source_stack_id} />}
        <nav className="image-workspace-menu" aria-label="Workspace menu"><h1>Annotate Morphology</h1>
          <button type="button" disabled={busy} onClick={() => setActiveId(null)}>
            ← Cells
          </button>
          <Link className="dock-span" to={`/projects/${projectId}`}>Project</Link>
          <button
            type="button"
            disabled={navLocked || !prevCell}
            onClick={() => prevCell && setActiveId(prevCell.id)}
          >
            Previous
          </button>
          <button
            type="button"
            disabled={navLocked || !nextCell}
            onClick={() => nextCell && setActiveId(nextCell.id)}
          >
            Next
          </button>
          <span className="dock-span">
            Cell{cellIndex >= 0 ? ` · ${cellIndex + 1}/${ordered.length}` : ""}
          </span>
          {cell.stack_name && <span className="stack-context" tabIndex={0} title={cell.stack_name}>{cell.stack_name}</span>}
          {cell.tile_xy && <span className="dock-span">Tile {cell.tile_xy.join(",")}</span>}
          <strong className="dock-span">{cell.label || cell.id.slice(0, 8)}</strong>
          <span className="muted dock-span">
            {size}px · plane {planeKey}
          </span>
          {planes.map((key) => (
            <button
              key={key}
              type="button"
              className={key === planeKey ? "active" : ""}
              disabled={busy} onClick={() => setPlaneKey(key)}
            >
              {key}
            </button>
          ))}
          {!cell.complete ? (
            <button className="primary guest-hidden dock-span" disabled={busy} onClick={markComplete}>
              Mark complete
            </button>
          ) : (
            <button className="guest-hidden dock-span" type="button" onClick={reopen}>
              Reopen
            </button>
          )}
          <span className="workspace-save-state dock-span">{busy ? "Saving…" : status || "Saved"}</span>
        </nav>

        {error && (
          <div className="status-pill bad">
            {error}
          </div>
        )}

          <div className="toolbar guest-hidden">
            <button
              type="button"
              className={!ruler.active && tool === "draw" ? "active" : ""}
              disabled={cell.complete || busy}
              onClick={() => {ruler.deactivate(); setTool("draw");}}
            >
              Draw
            </button>
            <button
              type="button"
              className={!ruler.active && tool === "erase" ? "active" : ""}
              disabled={cell.complete || busy}
              onClick={() => {ruler.deactivate(); setTool("erase");}}
            >
              Erase
            </button>
            <button
              type="button"
              className={showMask ? "active" : ""}
              title="Toggle mask overlay (X)"
              aria-pressed={showMask}
              onClick={() => setShowMask((v) => !v)}
            >
              X · {showMask ? "Hide mask" : "Show mask"}
            </button>
            <span className="muted" style={{ marginLeft: 8 }}>
              Quality
            </span>
            {[0, 1, 2, 3, 4, 5].map((n) => (
              <button
                key={n}
                type="button"
                className={cell.quality_rating === n ? "active" : ""}
                disabled={busy}
                title={`Rate mask quality ${n}/5`}
                onClick={() => setQuality(n)}
              >
                {n}
              </button>
            ))}
            <span className="target-hint">
              Right-drag or Shift+drag to trace a closed shape.
            </span>
          </div>

          <EditorTools ruler={ruler} path={cell.meta?.planes[planeKey] && cell.path + "/" + cell.meta.planes[planeKey]}
            size={"Mask area: " + area.toLocaleString() + " px²"} editable={editable} undo={undo} redo={redo}
            help="D draws · E erases · X toggles mask · 0-5 sets quality · Left/Right arrows go to the previous or next cell · Ctrl+click a painted pixel to delete the whole plane mask · Ctrl+Z / Ctrl+Y undo / redo. Stack History (when present) is separate from mask stroke undo."/>
          {projectId && activeId && cell && (
            <Part2CellModels
              projectId={projectId}
              cellId={activeId}
              planeKey={planeKey}
              complete={cell.complete}
              onProposalUrl={setProposalUrl}
              onAccepted={() => setMaskRev((n) => n + 1)}
              onError={setError}
              onNotify={setStatus}
            />
          )}
        </ViewerDock>

        <div className="cascade-main">
          <div className="cascade-view">
            <AnnotationCanvas
              key={`${activeId}:${planeKey}`}
              planeId={`cellset:${activeId}:${planeKey}`}
              imageUrl={imageUrl}
              width={size}
              height={size}
              levels={1}
              mode={tool}
              editorControls measuring={ruler.active} rulerPoints={ruler.points} onMeasure={ruler.add}
              onMaskArea={setArea} onDeleteAt={(_, hit) => { if (hit) void changeMask({mode:"clear"}); }}
              readOnly={!ready}
              cells={canvasCells}
              selectedIds={activeId ? [activeId] : []}
              showMasks={showMask}
              showOutlines={showMask}
              fillOpacity={0.55}
              onSelect={() => {}}
              onLoopComplete={(pts) => {
                onLoopComplete(pts).catch((e) => setError(String(e.message || e)));
              }}
              onBranchComplete={() => {}}
            />
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="flow-page">
      <div>
        <Link to={`/projects/${projectId}`}>← Project</Link>
        <h1>Annotate Morphology (Model 2)</h1>
      </div>
      {error && <div className="status-pill bad">{error}</div>}
      {status && <div className="status-pill ok">{status}</div>}

      <details className="project-tools guest-hidden"><summary>Import cell folder</summary><form className="create-form" onSubmit={doImport}>
        
        <input
          value={importPath}
          onChange={(e) => setImportPath(e.target.value)}
          placeholder="Permitted path to a folder of same-size images"
          required
        />
        <button className="primary" type="submit">
          Import
        </button>
      </form></details>

      <section className="card">
        <h3>
          Cell folders ({cells.filter((c) => c.complete).length}/{cells.length} complete)
        </h3>
        <div className="cell-folders">
          {groupCellsByStackAndTile(cells).map(stack => (
            <details key={stack.key} open>
              <summary title={stack.title}>
                {stack.title} · {stack.cells.filter(c => c.complete).length} of {stack.cells.length} complete
              </summary>
              {stack.tiles.map(tile => (
                <details key={tile.key} open={stack.tiles.length <= 8}>
                  <summary>
                    {tile.title} · {tile.cells.filter(c => c.complete).length} of {tile.cells.length} complete
                  </summary>
                  {[false, true].map(done => {
                    const section = tile.cells.filter(c => c.complete === done)
                      .sort((a, b) => natural(a.label, b.label) || natural(a.id, b.id));
                    return section.length > 0 && (
                      <section key={String(done)}>
                        <h3>{done ? "Completed" : "Unfinished"}</h3>
                        {section.map(c => (
                          <button
                            key={c.id}
                            className={done ? "completed-cell" : ""}
                            onClick={() => setActiveId(c.id)}
                          >
                            {c.label || c.id} · {c.plane_count} planes
                            {(c.has_mask || Object.values(c.masks || {}).some(Boolean)) && " · mask"}
                            {c.quality_rating != null && " · Q" + c.quality_rating}
                            {done && " · ✓ Complete"}
                          </button>
                        ))}
                      </section>
                    );
                  })}
                </details>
              ))}
            </details>
          ))}
          {!cells.length && (
            <p className="help">Completing a box tile creates a folder for each saved cell. <Link to={`/projects/${projectId}?view=boxes`}>Annotate Boxes</Link></p>
          )}
        </div>
      </section>

      {activeId && !imageUrl && <p className="muted">Loading cell…</p>}
    </div>
  );
}
