import { useEffect, useMemo, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import AnnotationCanvas, { ToolMode } from "../components/AnnotationCanvas";
import { api, uid, isGuest } from "../lib/api";
import { Part1StackModels } from "../components/Part1StackModels";
import { Overlay, Part1TileModels } from "../components/Part1TileModels";
import { COMMITTED, PROPOSAL_COLOR, Sourced, sourceColors, sourceLabel } from "../lib/boxSources";

import { EditorTools, useHistory, useRuler, useEditorKeys } from "../components/EditorTools";

type ObjectClass = "whole_cell" | "fragment";
type Box = Sourced & {
  id: string;
  xyxy: number[];
  target_xy?: number[];
  deleted?: boolean;
  object_class?: ObjectClass;
};
type StainProposal = { xyxy: number[]; object_class: ObjectClass; area_px: number; score: number };
type NeighborBox = Box & { owner: string };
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
  box_count?: number;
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
  const [tool, setTool] = useState<ToolMode>("select");
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");
  const [busy, setBusy] = useState(false);
  const [proposals, setProposals] = useState<Overlay[]>([]);
  const [neighbors, setNeighbors] = useState<NeighborBox[]>([]);
  const [runNames, setRunNames] = useState<Record<string, string>>({});
  const [reviewing, setReviewing] = useState<Overlay | null>(null);
  const [online, setOnline] = useState(true);
  const [settingsReady, setSettingsReady] = useState(false);
  const [drawClass, setDrawClass] = useState<ObjectClass>("whole_cell");
  const [stainProposals, setStainProposals] = useState<StainProposal[]>([]);
  const [stainIndex, setStainIndex] = useState<number | null>(null);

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
      `/api/stacks/${stackId}/planes/${nextPlane}/detection-tiles?summary=true&tile_size=${tileSize}&overlap=${overlap}`,
    );
    setTiles([...res.tiles].sort((a, b) => a.row - b.row || a.col - b.col));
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
    setProposals([]);
    setStainProposals([]);
    setStainIndex(null);
    setNeighbors([]);
    setReviewing(null);
    setStatus("");
    setError("");
    if (!activeId) {
      setTile(null);
      setBoxes([]);
      setSelected("");
      setEditBox("");
      setTool("select");
      return;
    }
    setSearch((prev) => {
      const next = new URLSearchParams(prev);
      next.set("tileId", activeId);
      return next;
    });
    let cancelled = false;
    api<Tile>(`/api/detection-tiles/${activeId}`)
      .then((t) => {
        if (cancelled) return;
        setTile(t);
        setBoxes(t.boxes.filter((b) => !b.deleted));
        setSelected("");
        setEditBox("");
        setTool("select");
      })
      .catch((e) => {
        if (!cancelled) setError(String(e.message || e));
      });
    return () => {
      cancelled = true;
    };
  }, [activeId]);

  const plane = useMemo(
    () => (stack?.planes || []).find((p: any) => p.id === (tile?.plane_id || planeId)),
    [stack, tile, planeId],
  );

  const ruler = useRuler(activeId || "");
  const history = useHistory<Box[]>((activeId || "") + String(tile?.complete));
  const tileLink = tile && stackId
    ? `${window.location.origin}/stacks/${stackId}/boxes?plane=${encodeURIComponent(tile.plane_id)}&tileId=${encodeURIComponent(tile.id)}`
    : "";
  const editable = !!tile && !tile.complete && !isGuest();
  async function restore(direction:"undo"|"redo") {
    if (!editable || busy || !tile) return;
    const rows = direction === "undo" ? history.past : history.future;
    if (!rows.length) return;
    setBusy(true);
    try {
      await saveBoxes(rows[rows.length-1], tile.version, direction);
      setSelected(""); setReviewing(null); setEditBox(""); setTool("select");
      setStatus("Boxes saved");
    } catch (err:any) { setError(err.message); }
    finally { setBusy(false); }
  }
  const undo = editable && !busy && history.past.length ? () => void restore("undo") : undefined;
  const redo = editable && !busy && history.future.length ? () => void restore("redo") : undefined;
  useEditorKeys(event => {
    if (!activeId) return;
    if (event.key === "Escape") ruler.deactivate();
    const key = event.key.toLowerCase();
    if ((event.ctrlKey || event.metaKey) && !event.altKey && (key === "z" || key === "y")) {
      event.preventDefault();
      if (key === "y" || event.shiftKey) redo?.();
      else undo?.();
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
  const startedCount = tiles.filter((t) => !t.complete && (t.boxes?.length ?? t.box_count ?? 0) > 0).length;
  const orderedTiles = useMemo(
    () => [...tiles].sort((a, b) => a.row - b.row || a.col - b.col),
    [tiles],
  );
  const tileIndex = orderedTiles.findIndex((t) => t.id === (tile?.id || activeId));
  const prevTile = tileIndex > 0 ? orderedTiles[tileIndex - 1] : null;
  const nextTile = tileIndex >= 0 && tileIndex < orderedTiles.length - 1 ? orderedTiles[tileIndex + 1] : null;
  const tileReady = !!tile && tile.id === activeId;
  const navLocked = busy || !tileReady;

  // Saved boxes of the overlapping neighbour tiles, and stack runs (to name model boxes).
  useEffect(() => {
    if (!tile || isGuest()) return;
    let active = true;
    Promise.all([
      api<NeighborBox[]>(`/api/detection-tiles/${tile.id}/neighbor-boxes`),
      api<{ id: string; name: string }[]>(`/api/stacks/${stackId}/part1/runs`),
    ])
      .then(([near, planeRuns]) => {
        if (!active) return;
        setNeighbors(near);
        setRunNames(Object.fromEntries(planeRuns.map((r) => [r.id, r.name])));
      })
      .catch((e) => active && setError(String(e.message || e)));
    return () => {
      active = false;
    };
  }, [tile?.id, tile?.version]);

  const colors = useMemo(
    () => sourceColors([...boxes, ...neighbors].map((b) => sourceLabel(b, runNames))),
    [boxes, neighbors, runNames],
  );
  const legend = useMemo(() => {
    const count: Record<string, number> = {};
    for (const b of boxes) {
      const label = sourceLabel(b, runNames);
      count[label] = (count[label] || 0) + 1;
    }
    return Object.entries(count).sort(([a], [b]) => (a === COMMITTED ? -1 : b === COMMITTED ? 1 : a.localeCompare(b)));
  }, [boxes, runNames]);

  const canvasBoxes = useMemo(() => {
    if (!tile) return [];
    return boxes.map((b) => ({
      id: b.id,
      xyxy: [b.xyxy[0] + tile.x, b.xyxy[1] + tile.y, b.xyxy[2] + tile.x, b.xyxy[3] + tile.y],
      color: b.object_class === "fragment" ? "#d97706" : colors[sourceLabel(b, runNames)],
    }));
  }, [boxes, tile, colors, runNames]);

  // Neighbour boxes are shown for context; clicking one offers to open the tile that owns it.
  const overlays = useMemo<Overlay[]>(
    () => [
      ...proposals,
      ...neighbors.map((b) => ({
        id: "saved/" + b.id, xyxy: b.xyxy, color: colors[sourceLabel(b, runNames)],
        reviewed: true, owner: b.owner, score: 0, run: "", proposal: 0,
      })),
    ],
    [proposals, neighbors, colors, runNames],
  );
  const proposal = overlays.find((p) => p.id === selected);
  const stainOverlays = useMemo(() => {
    if (!tile) return [];
    return stainProposals.map((p, i) => ({
      id: "stain/" + i,
      xyxy: [p.xyxy[0] + tile.x, p.xyxy[1] + tile.y, p.xyxy[2] + tile.x, p.xyxy[3] + tile.y],
      color: p.object_class === "fragment" ? "#d97706" : "#7c3aed",
    }));
  }, [stainProposals, tile]);
  const canvasHits = useMemo(
    () => [...stainOverlays, ...proposals, ...canvasBoxes, ...overlays.filter((row) => row.reviewed)],
    [stainOverlays, proposals, canvasBoxes, overlays],
  );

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

  function clipToTile(xyxy: number[]) {
    if (!tile || !plane) return xyxy;
    return [
      Math.max(tile.x, Math.min(tile.x + tile.width, Math.floor(xyxy[0]))),
      Math.max(tile.y, Math.min(tile.y + tile.height, Math.floor(xyxy[1]))),
      Math.max(tile.x, Math.min(tile.x + tile.width, Math.ceil(xyxy[2]))),
      Math.max(tile.y, Math.min(tile.y + tile.height, Math.ceil(xyxy[3]))),
    ];
  }

  // A finished rectangle is saved straight away: boxes have no soma/target point to mark.
  async function rectDone(rect: number[]) {
    if (!tile || tile.complete || !plane || busy) return;
    const clipped = clipToTile(rect);
    if (clipped[2] - clipped[0] < 8 || clipped[3] - clipped[1] < 8) return;
    if (reviewing) {
      await acceptProposal(reviewing, clipped);
      return;
    }
    try {
      setBusy(true);
      setError("");
      const localRect = toLocal(clipped);
      const id = editBox || uid();
      const next = editBox
        ? boxes.map((b) => (b.id === editBox ? { ...b, xyxy: localRect, deleted: false } : b))
        : [...boxes, { id, xyxy: localRect, object_class: drawClass }];
      const saved = await saveBoxes(next, tile.version);
      setSelected(id);
      setEditBox("");
      setTool("select");
      if (saved) setStatus("Box saved");
    } catch (e: any) {
      setError(e.message || String(e));
    } finally {
      setBusy(false);
    }
  }

  function applyTile(next: Tile) {
    setTile(next);
    setBoxes(next.boxes.filter((b) => !b.deleted));
    setTiles((prev) => prev.map((t) => (t.id === next.id ? { ...t, ...next } : t)));
    setSelected("");
  }

  function reviewError(err: unknown) {
    const raw = err instanceof Error ? err.message : String(err);
    try {
      const parsed = JSON.parse(raw) as { detail?: unknown };
      if (typeof parsed.detail === "string") return parsed.detail;
    } catch {
      /* FastAPI already returned plain text. */
    }
    return raw;
  }

  async function acceptProposal(p: Overlay, bounds?: number[]) {
    if (!tile) return;
    if (tile.complete) {
      setError("This tile is complete. Reopen it to accept model proposals.");
      return;
    }
    if (busy) return;
    try {
      setBusy(true);
      setError("");
      await decide(p, "accept", bounds ? clipToTile(bounds) : undefined);
    } catch (e: unknown) {
      setError(reviewError(e));
    } finally {
      setBusy(false);
    }
  }

  async function decide(p: Overlay, decision: string, bounds?: number[]) {
    if (!tile) return;
    if (tile.complete) {
      setError("This tile is complete. Reopen it to accept or reject model proposals.");
      return;
    }
    const result = await api<{ tile: Tile }>(
      `/api/detection-tiles/${tile.id}/part1/runs/${p.run}/proposals/${p.proposal}`,
      {
        method: "POST",
        body: JSON.stringify({
          decision,
          bounds,
          version: tile.version,
          object_class: p.object_class || drawClass,
        }),
      },
    );
    setTile(result.tile);
    setBoxes(result.tile.boxes.filter((b: Box) => !b.deleted));
    setTiles((prev) => prev.map((t) => (t.id === result.tile.id ? { ...t, ...result.tile } : t)));
    setProposals((prev) => prev.filter((row) => row.id !== p.id));
    setReviewing(null);
    setSelected("");
    setTool("select");
    setStatus(decision === "accept" ? "Proposal saved" : "Proposal rejected");
  }

  async function modifyBox(id: string, bounds: number[]) {
    if (!tile || tile.complete) return;
    try {
      setBusy(true);
      const next = boxes.map((b) => (b.id === id ? { ...b, xyxy: toLocal(bounds) } : b));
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

  async function proposeStain() {
    if (!tile || tile.complete || busy) return;
    setBusy(true);
    setError("");
    try {
      const res = await api<{ proposals: StainProposal[]; whole_cell: number; fragment: number }>(
        `/api/detection-tiles/${tile.id}/propose-stain`,
        { method: "POST" },
      );
      setStainProposals(res.proposals || []);
      setStainIndex(null);
      setStatus(
        `Stain proposer: ${res.whole_cell} whole-cell and ${res.fragment} fragment proposals. Review before accepting.`,
      );
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function acceptStain(index: number, objectClass: ObjectClass) {
    if (!tile || tile.complete || busy) return;
    const proposal = stainProposals[index];
    if (!proposal) return;
    try {
      setBusy(true);
      const id = uid();
      const next = [
        ...boxes,
        { id, xyxy: proposal.xyxy, object_class: objectClass },
      ];
      await saveBoxes(next, tile.version);
      setStainProposals((prev) => prev.filter((_, i) => i !== index));
      setStainIndex(null);
      setSelected(id);
      setStatus(objectClass === "fragment" ? "Fragment saved" : "Whole cell saved");
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function setSelectedClass(objectClass: ObjectClass) {
    if (!tile || !selectedBox || tile.complete || busy) return;
    try {
      setBusy(true);
      const next = boxes.map((b) => (b.id === selectedBox.id ? { ...b, object_class: objectClass } : b));
      await saveBoxes(next, tile.version);
      setStatus(objectClass === "fragment" ? "Marked as fragment" : "Marked as whole cell");
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  if (!stack) return <p style={{ padding: "1rem" }}>{error || "Loading…"} {error && <Link to="/">Back to projects</Link>}</p>;

  if (tile && plane) {
    return (
      <div className="cascade-page image-first">
        <aside className="viewer-dock">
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
          <button
            type="button"
            disabled={navLocked || !prevTile}
            onClick={() => prevTile && setActiveId(prevTile.id)}
          >
            Previous
          </button>
          <span>
            Tile {tile.col},{tile.row}
            {tileIndex >= 0 ? ` · ${tileIndex + 1}/${orderedTiles.length}` : ""}
          </span>
          <button
            type="button"
            disabled={navLocked || !nextTile}
            onClick={() => nextTile && setActiveId(nextTile.id)}
          >
            Next
          </button>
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
          <div className="status-pill bad">
            {error}
          </div>
        )}

          {!isGuest() ? (
            <Part1TileModels
              key={tile.id}
              stackId={stack.id}
              tileId={tile.id}
              version={tile.version}
              complete={tile.complete}
              onOverlay={setProposals}
              onTile={applyTile}
              onError={setError}
              onNotify={setStatus}
              toolbarExtra={
                <>
                  <button
                    type="button"
                    className={drawClass === "whole_cell" ? "active" : ""}
                    disabled={busy || tile.complete}
                    onClick={() => setDrawClass("whole_cell")}
                  >
                    Whole cell
                  </button>
                  <button
                    type="button"
                    className={drawClass === "fragment" ? "active" : ""}
                    disabled={busy || tile.complete}
                    onClick={() => setDrawClass("fragment")}
                  >
                    Fragment
                  </button>
                  <button type="button" disabled={busy || tile.complete} onClick={() => void proposeStain()}>
                    Propose from stain
                  </button>
                  <button type="button" disabled={!selectedBox || busy || tile.complete} onClick={() => void setSelectedClass("whole_cell")}>
                    Mark whole cell
                  </button>
                  <button type="button" disabled={!selectedBox || busy || tile.complete} onClick={() => void setSelectedClass("fragment")}>
                    Mark fragment
                  </button>
                  <button type="button" disabled={!selectedBox || busy || tile.complete} onClick={() => void deleteSelected(selected)}>
                    Delete
                  </button>
                  {editBox && <span className="target-hint">Redraw: right-click opposite corners.</span>}
                  {reviewing && !editBox && <span className="target-hint">Redraw proposal: right-click opposite corners.</span>}
                  <EditorTools
                    inline
                    ruler={ruler}
                    path={tileLink}
                    bounds={"Origin (" + tile.x + ", " + tile.y + "), " + tile.width + " × " + tile.height + " px"}
                    size={selectedBox ? "Box: " + (selectedBox.xyxy[2]-selectedBox.xyxy[0]) + " × " + (selectedBox.xyxy[3]-selectedBox.xyxy[1]) + " px" : ""}
                    editable={editable}
                    undo={undo}
                    redo={redo}
                    help="Left-drag pans. Right-click one corner, then right-click the opposite corner to draw a box. Click inside a box to select it. Shift+drag moves a selected box; Shift+drag a corner resizes. Ctrl+click deletes. Escape cancels an unfinished box. Ctrl+Z / Ctrl+Y undo / redo."
                  />
                </>
              }
            />
          ) : (
            <div className="toolbar tile-chrome-bar">
              <EditorTools
                inline
                ruler={ruler}
                path={tileLink}
                bounds={"Origin (" + tile.x + ", " + tile.y + "), " + tile.width + " × " + tile.height + " px"}
                size={selectedBox ? "Box: " + (selectedBox.xyxy[2]-selectedBox.xyxy[0]) + " × " + (selectedBox.xyxy[3]-selectedBox.xyxy[1]) + " px" : ""}
                editable={false}
                help="Left-drag pans. Wheel to zoom."
              />
            </div>
          )}
          <div className="box-legend" data-testid="box-legend">
            {legend.length ? legend.map(([label, n]) => (
              <span key={label}><i className="swatch" style={{ borderColor: colors[label] }} /> {label} ({n})</span>
            )) : <span className="muted">No boxes on this tile yet</span>}
            {proposals.length > 0 && <span><i className="swatch" style={{ borderColor: PROPOSAL_COLOR }} /> Not committed yet ({proposals.length})</span>}
            {stainProposals.length > 0 && <span><i className="swatch" style={{ borderColor: "#7c3aed" }} /> Stain proposals ({stainProposals.length})</span>}
            <span className="muted">
              {boxes.filter((b) => b.object_class !== "fragment").length} whole cells ·{" "}
              {boxes.filter((b) => b.object_class === "fragment").length} fragments
            </span>
            {neighbors.length > 0 && <span className="muted">Boxes reaching in from neighbouring tiles use the same colours.</span>}
          </div>
          {proposal && !proposal.id.startsWith("error/") && <div>{proposal.run && Number.isFinite(proposal.score) && `Confidence ${proposal.score.toFixed(3)}`} {proposal.reviewed ?
            <button onClick={()=>setActiveId(proposal.owner)}>Open saved cell’s tile</button> : tile.complete ? <>
            <span className="muted">This tile is complete. Reopen it to accept or reject model proposals.</span>
            <button type="button" onClick={() => void reopen()}>Reopen tile</button>
            </> : <>
            <button disabled={busy} onClick={()=>void acceptProposal(proposal)}>Accept</button>
            <button disabled={busy} onClick={()=>{setReviewing(proposal);setEditBox("");ruler.deactivate();setTool("select");}}>Redraw and accept</button>
            <button disabled={busy} onClick={()=>decide(proposal,"reject").catch(e=>setError(reviewError(e)))}>Reject</button></>}</div>}
          {stainIndex != null && stainProposals[stainIndex] && !tile.complete && (
            <div>
              Stain proposal ({stainProposals[stainIndex].object_class === "fragment" ? "fragment" : "whole cell"})
              <button disabled={busy} onClick={() => void acceptStain(stainIndex, "whole_cell")}>Accept as whole cell</button>
              <button disabled={busy} onClick={() => void acceptStain(stainIndex, "fragment")}>Accept as fragment</button>
              <button disabled={busy} onClick={() => { setStainProposals((prev) => prev.filter((_, i) => i !== stainIndex)); setStainIndex(null); }}>Reject</button>
            </div>
          )}
        </aside>

        <div className="cascade-main">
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
              mode="select"
              readOnly={isGuest() || busy || tile.complete}
              cells={[]}
              selectedIds={[]}
              showMasks={false}
              showOutlines={false}
              fillOpacity={0.3}
              boxes={canvasHits}
              selectedBoxId={selected}
              quickBoxes
              hideTargets
              region={{ x: tile.x, y: tile.y, width: tile.width, height: tile.height }}
              onBoxDrawStart={() => {
                setEditBox("");
                setSelected("");
                ruler.deactivate();
                setTool("select");
              }}
              onBoxSelect={(id) => {
                if (id === "draft") return;
                if (id.startsWith("stain/")) {
                  setStainIndex(Number(id.slice(6)));
                  setSelected("");
                  return;
                }
                setStainIndex(null);
                setSelected(id);
                setReviewing(null);
                setTool("select");
              }}
              onBoxChange={(id, bounds) => {
                if (id.startsWith("stain/")) return;
                const p=overlays.find(row=>row.id===id);
                if(p){if(!p.reviewed){void acceptProposal(p,bounds);}return;}
                if (id === "draft") return;
                modifyBox(id, bounds);
              }}
              onBoxComplete={(rect) => void rectDone(rect)}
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

      {!isGuest() && (
        <Part1StackModels
          projectId={stack.project_id}
          stackId={stack.id}
          tileSize={tileSize}
          overlap={overlap}
          onChanged={() => void loadTiles().catch((e) => setError(String(e.message || e)))}
          onError={setError}
          onNotify={setStatus}
        />
      )}
      {status && !activeId && <div className="status-pill" style={{ margin: "0.5rem 0" }}>{status}</div>}

      <section className="tiles-board-wrap">
        {gridMeta.cols > 0 && gridMeta.rows > 0 ? (
          <div
            className="tiles-board"
            style={{
              gridTemplateColumns: `repeat(${gridMeta.cols}, minmax(0, 1fr))`,
            }}
          >
            {Array.from({ length: gridMeta.rows }, (_, row) =>
              Array.from({ length: gridMeta.cols }, (_, col) => {
                const t = gridMeta.byKey.get(`${col},${row}`);
                if (!t) {
                  return <div key={`${col}-${row}`} className="tile-cell empty" />;
                }
                const nBoxes = t.boxes?.filter((b) => !b.deleted).length ?? t.box_count ?? 0;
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
