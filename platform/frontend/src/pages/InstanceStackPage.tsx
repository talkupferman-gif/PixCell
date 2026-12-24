import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import AnnotationCanvas, { ToolMode } from "../components/AnnotationCanvas";
import { drafts, forget, remember } from "../lib/draftQueue";
import { api, getToken, uid } from "../lib/api";

type Plane = {
  id: string;
  order_index: number;
  z_um: number | null;
  filename: string;
  missing: boolean;
  width: number;
  height: number;
  levels: number;
};
type StackDetail = {
  id: string;
  project_id: string;
  name: string;
  revision: number;
  planes: Plane[];
};
type MaskBox = {
  x: number;
  y: number;
  width: number;
  height: number;
  mask_path?: string;
  suggestion_url?: string;
  revision: number;
};
type ViewerCell = {
  id: string;
  stable_id: string;
  color: string;
  origin: string;
  mask: MaskBox | null;
};
type ProposalCell = {
  cell_id: string;
  x: number;
  y: number;
  width: number;
  height: number;
};

export default function InstanceStackPage() {
  const { projectId, stackId } = useParams();
  const [stack, setStack] = useState<StackDetail | null>(null);
  const [planeIndex, setPlaneIndex] = useState(0);
  const [mode, setMode] = useState<ToolMode>("draw");
  const [showMasks, setShowMasks] = useState(true);
  const [fillOpacity, setFillOpacity] = useState(0.35);
  const [brushRadius, setBrushRadius] = useState(6);
  const [handCells, setHandCells] = useState<ViewerCell[]>([]);
  const [proposalCells, setProposalCells] = useState<ViewerCell[]>([]);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [revision, setRevision] = useState(0);
  const [error, setError] = useState("");
  const [saveState, setSaveState] = useState("saved");

  const planes = useMemo(
    () => (stack?.planes || []).filter((plane) => !plane.missing),
    [stack],
  );
  const plane = planes[planeIndex];
  const cells = useMemo(() => [...proposalCells, ...handCells], [proposalCells, handCells]);

  const refreshStack = useCallback(async () => {
    const next = await api<StackDetail>(`/api/stacks/${stackId}`);
    setStack(next);
    setRevision(next.revision);
  }, [stackId]);

  const refreshHand = useCallback(async () => {
    if (!plane || !stackId) return;
    const res = await api<{ revision: number; cells: ViewerCell[] }>(
      `/api/stacks/${stackId}/annotations?plane_id=${plane.id}&x=0&y=0&width=${plane.width}&height=${plane.height}`,
    );
    setHandCells(res.cells);
    setRevision(res.revision);
  }, [stackId, plane]);

  const refreshProposals = useCallback(async () => {
    if (!projectId || !stackId) return;
    const res = await api<{ cells: ProposalCell[] }>(
      `/api/projects/${projectId}/stacks/${stackId}/instance-proposals?plane_index=${planeIndex}`,
    );
    setProposalCells(
      res.cells.map((cell) => ({
        id: `proposal:${cell.cell_id}`,
        stable_id: cell.cell_id,
        color: "#ffab40",
        origin: "proposal",
        mask: {
          x: cell.x,
          y: cell.y,
          width: cell.width,
          height: cell.height,
          suggestion_url: `/api/projects/${projectId}/stacks/${stackId}/instance-proposal-mask?plane_index=${planeIndex}&cell_id=${encodeURIComponent(cell.cell_id)}`,
          revision: 1,
        },
      })),
    );
  }, [projectId, stackId, planeIndex]);

  useEffect(() => {
    refreshStack().catch((err: Error) => setError(err.message));
  }, [refreshStack]);

  useEffect(() => {
    refreshHand().catch((err: Error) => setError(err.message));
    refreshProposals().catch(() => setProposalCells([]));
  }, [refreshHand, refreshProposals]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement;
      if (target?.closest("input,textarea,select,[contenteditable=true]")) return;
      if (event.key === "x" || event.key === "X") setShowMasks((value) => !value);
      if (event.key === "[") setPlaneIndex((index) => Math.max(0, index - 1));
      if (event.key === "]") setPlaneIndex((index) => Math.min(planes.length - 1, index + 1));
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [planes.length]);

  const draftOwner = (() => {
    try {
      return JSON.parse(atob((getToken() || "").split(".")[1].replace(/-/g, "+").replace(/_/g, "/"))).sub;
    } catch {
      return "signed-out";
    }
  })();

  useEffect(() => {
    let canceled = false;
    const replay = async () => {
      if (!stackId) return;
      for (const item of drafts(stackId, draftOwner)) {
        if (canceled) return;
        try {
          const result = await api<{ status: string }>(`/api/stacks/${stackId}/ops`, {
            method: "POST",
            body: JSON.stringify(item),
          });
          forget(stackId, draftOwner, item.client_op_id);
          if (result.status === "conflict") {
            setSaveState("conflict");
            await refreshHand();
            return;
          }
        } catch {
          setSaveState("disconnected");
          return;
        }
      }
      if (!canceled) refreshHand().catch(() => {});
    };
    replay();
    window.addEventListener("online", replay);
    return () => {
      canceled = true;
      window.removeEventListener("online", replay);
    };
  }, [stackId, draftOwner, refreshHand]);

  async function sendOp(op_type: string, payload: Record<string, unknown>) {
    if (!stackId) return;
    setSaveState("pending");
    const item = { client_op_id: uid(), base_revision: revision, op_type, payload };
    remember(stackId, draftOwner, item);
    try {
      const res = await api<{ status: string; result_revision: number }>(`/api/stacks/${stackId}/ops`, {
        method: "POST",
        body: JSON.stringify(item),
      });
      forget(stackId, draftOwner, item.client_op_id);
      if (res.status === "conflict") {
        setSaveState("conflict");
        await refreshHand();
        return;
      }
      setRevision(res.result_revision);
      setSaveState("saved");
      await refreshHand();
    } catch (err) {
      setSaveState("disconnected");
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  async function onLoopComplete(points: { x: number; y: number }[]) {
    if (!plane) return;
    const handIds = selectedIds.filter((id) => !id.startsWith("proposal:"));
    if (mode === "erase" && selectedIds.some((id) => id.startsWith("proposal:")) && handIds.length === 0) {
      setError("Proposal masks are not editable. Draw a new training mask instead.");
      return;
    }
    const pts = points.map((point) => [point.x, point.y]);
    if (mode === "erase") {
      await sendOp("erase", { plane_id: plane.id, points: pts, cell_ids: handIds, radius: brushRadius });
    } else if (handIds.length === 1 && mode === "draw") {
      await sendOp("add_to_cell", { cell_id: handIds[0], plane_id: plane.id, points: pts, radius: brushRadius });
    } else {
      await sendOp("draw_new", { plane_id: plane.id, points: pts, grade: 0, radius: brushRadius });
    }
  }

  if (!stack || !plane) {
    return <div style={{ padding: "1rem" }}>{error || "Loading stack…"}</div>;
  }

  return (
    <div className="workspace instance-workspace">
      <aside className="panel">
        <Link to={`/projects/${projectId}`}>← {stack.name}</Link>
        <h3>{stack.name}</h3>
        <div className="status-pill">{saveState}</div>
        <p className="help">
          Left-drag paints a brush mask. Right-drag pans. X shows or hides masks. Not every nucleus
          is a marked cell.
        </p>
        <h4>Hand masks</h4>
        <div className="cell-list">
          {handCells.map((cell) => (
            <button
              key={cell.id}
              className={selectedIds.includes(cell.id) ? "active" : ""}
              style={{ borderLeft: `4px solid ${cell.color}` }}
              onClick={() => setSelectedIds([cell.id])}
            >
              {cell.stable_id}
            </button>
          ))}
        </div>
        <h4>Model proposals</h4>
        <div className="cell-list">
          {proposalCells.length === 0 && <p className="muted">No proposal masks on this plane.</p>}
          {proposalCells.map((cell) => (
            <button
              key={cell.id}
              className={selectedIds.includes(cell.id) ? "active" : ""}
              style={{ borderLeft: `4px solid ${cell.color}` }}
              onClick={() => setSelectedIds([cell.id])}
            >
              {cell.stable_id}
            </button>
          ))}
        </div>
        {selectedIds[0] && !selectedIds[0].startsWith("proposal:") && (
          <button
            onClick={() => sendOp("delete", { cell_id: selectedIds[0], cell_ids: selectedIds })}
          >
            Delete selected mask
          </button>
        )}
      </aside>
      <div className="canvas-wrap">
        <div className="toolbar">
          {(["select", "draw", "erase"] as ToolMode[]).map((item) => (
            <button key={item} className={mode === item ? "active" : ""} onClick={() => setMode(item)}>
              {item}
            </button>
          ))}
          <button onClick={() => setShowMasks((value) => !value)}>Masks (X)</button>
          <label className="muted">
            Brush
            <input
              aria-label="Brush radius"
              type="range"
              min={1}
              max={24}
              step={1}
              value={brushRadius}
              onChange={(e) => setBrushRadius(Number(e.target.value))}
            />
          </label>
          <label className="muted">
            Opacity
            <input
              type="range"
              min={0.1}
              max={0.9}
              step={0.05}
              value={fillOpacity}
              onChange={(e) => setFillOpacity(Number(e.target.value))}
            />
          </label>
        </div>
        <AnnotationCanvas
          brushPaint
          brushRadius={brushRadius}
          planeId={plane.id}
          width={plane.width}
          height={plane.height}
          levels={plane.levels || 1}
          mode={mode}
          showMasks={showMasks}
          showOutlines={false}
          fillOpacity={fillOpacity}
          cells={cells}
          selectedIds={selectedIds}
          onSelect={(ids, additive) =>
            setSelectedIds((prev) => (additive ? Array.from(new Set([...prev, ...ids])) : ids))
          }
          onLoopComplete={onLoopComplete}
          onBranchComplete={() => undefined}
        />
        <div className="zbar">
          <input
            aria-label="Focal plane"
            type="range"
            min="0"
            max={Math.max(0, planes.length - 1)}
            value={planeIndex}
            onChange={(e) => setPlaneIndex(Number(e.target.value))}
          />
          <button onClick={() => setPlaneIndex((index) => Math.max(0, index - 1))} disabled={planeIndex === 0}>
            Prev [
          </button>
          <span>
            Plane {planeIndex + 1}/{planes.length} · z={plane.z_um ?? "?"} µm · {plane.filename}
          </span>
          <button
            onClick={() => setPlaneIndex((index) => Math.min(planes.length - 1, index + 1))}
            disabled={planeIndex >= planes.length - 1}
          >
            ] Next
          </button>
          {error && <span className="status-pill bad">{error}</span>}
        </div>
      </div>
    </div>
  );
}
