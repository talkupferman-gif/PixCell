import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import AnnotationCanvas, { ToolMode } from "../components/AnnotationCanvas";
import WorkspaceDialog from "../components/WorkspaceDialog";
import ReviewPanel from "../components/ReviewPanel";
import CascadeReview from "../components/CascadeReview";
import { api, uid, getToken, conditionalGet } from "../lib/api";
import { remember, forget, drafts } from "../lib/draftQueue";

const EMPTY: any[] = [];
const defaults = {
  donor_id: "",
  split: "train",
  order_confirmed: false,
  alignment_reviewed: false,
  pixel_size_um: null,
  z_um: null,
  depth_mode: "unverified",
};

export default function CascadePage() {
  const { stackId } = useParams();
  const draftOwner = (() => {
    try {
      return JSON.parse(
        atob(
          (getToken() || "")
            .split(".")[1]
            .replace(/-/g, "+")
            .replace(/_/g, "/"),
        ),
      ).sub;
    } catch {
      return "signed-out";
    }
  })();
  const boxDraftKey = `cascade-draft:${draftOwner}:${stackId}`;
  const [stack, setStack] = useState<any>(null),
    [state, setState] = useState<any>({ items: [], cells: [], revision: 0 });
  const [workspace, setWorkspace] = useState<"boxes" | "masks">("boxes"),
    [planeIndex, setPlaneIndex] = useState(0);
  const [selected, setSelected] = useState(""),
    [tool, setTool] = useState<ToolMode>("select"),
    [newRect, setNewRect] = useState<number[] | null>(null);
  const [editBox, setEditBox] = useState("");
  const [regionKind, setRegionKind] = useState("box"),
    [attach, setAttach] = useState("");
  const [error, setError] = useState(""),
    [status, setStatus] = useState(""),
    [busy, setBusy] = useState(false);
  const [draftSettings, setDraftSettings] = useState<any>(null),
    [spacing, setSpacing] = useState<string | null>(null),
    [zs, setZs] = useState<string | null>(null);
  const [cropSize, setCropSize] = useState(512),
    [cropIndex, setCropIndex] = useState(0),
    [radius, setRadius] = useState(2);
  const [annotations, setAnnotations] = useState<Record<string, any[]>>({}),
    [view, setView] = useState<any>(null);
  const [datasets, setDatasets] = useState<any[]>([]),
    [models, setModels] = useState<any[]>([]),
    [datasetId, setDatasetId] = useState("");
  const [available, setAvailable] = useState<any[]>([]),
    [chosenStacks, setChosenStacks] = useState<string[]>([]);
  const [stage, setStage] = useState("detector"),
    [parent, setParent] = useState(""),
    [epochs, setEpochs] = useState(50);
  const [advanced, setAdvanced] = useState(
    '{"width":32,"samples":200,"val_samples":40,"batch_size":1,"lr":0.0003}',
  );
  const [detector, setDetector] = useState(""),
    [segmenter, setSegmenter] = useState("");
  const [events, setEvents] = useState<any[]>([]),
    [conflict, setConflict] = useState<any>(null);
  const [showMasks, setShowMasks] = useState(true),
    [outlines, setOutlines] = useState(false);
  const [search, setSearch] = useState(""),
    [targetPage, setTargetPage] = useState(0);
  const [neighbors, setNeighbors] = useState(true);
  const [online, setOnline] = useState(navigator.onLine),
    [pending, setPending] = useState(0);
  const [catalogRevision, setCatalogRevision] = useState(0);
  const activeStack = useRef(stackId);
  activeStack.current = stackId;
  const refreshing = useRef<{
    key?: string;
    promise?: Promise<void>;
    stack?: any;
    etag?: string;
  }>({});
  const [dialog, setDialog] = useState("");
  const [undoItems, setUndoItems] = useState<any[]>([]),
    [redoItems, setRedoItems] = useState<any[]>([]);
  const replaying = useRef(false);
  const [detectorOptions, setDetectorOptions] = useState({
    size: 512,
    scale: 1,
    width: 32,
  });
  const [maskOptions, setMaskOptions] = useState({
    size: 512,
    width: 32,
    topology: 0.15,
  });
  const acting = useRef(false);
  const maskRequest = useRef(0);
  const refresh = useCallback(async () => {
    if (refreshing.current.key !== stackId)
      refreshing.current = { key: stackId };
    const cache = refreshing.current;
    if (cache.promise) return cache.promise;
    cache.promise = (async () => {
      const [s, c] = await Promise.all([
        cache.stack
          ? Promise.resolve(cache.stack)
          : api(`/api/stacks/${stackId}`),
        conditionalGet(`/api/stacks/${stackId}/cascade`, cache.etag),
      ]);
      if (activeStack.current !== stackId) return;
      cache.stack = s;
      cache.etag = c.etag;
      setStack(s);
      if (c.data) setState(c.data);
      // A recovered connection should not leave a stale red network warning.
      setError((previous) =>
        /Failed to fetch|NetworkError|Network request failed/.test(previous)
          ? ""
          : previous,
      );
    })();
    try {
      await cache.promise;
    } finally {
      cache.promise = undefined;
    }
  }, [stackId]);
  useEffect(() => {
    refresh().catch((e) => setError(String(e)));
    const timer = setInterval(() => {
      if (navigator.onLine && !document.hidden)
        refresh().catch((e) => setError(String(e)));
    }, 4000);
    return () => clearInterval(timer);
  }, [refresh]);
  useEffect(() => {
    let stopped = false;
    let running = false;
    const replay = async () => {
      if (!stackId || running) return;
      const queue = drafts(stackId, draftOwner);
      setPending(queue.length);
      if (!queue.length || !navigator.onLine) return;
      running = true;
      try {
        for (const item of queue) {
          if (stopped) return;
          try {
            const result = await api(`/api/stacks/${stackId}/ops`, {
              method: "POST",
              body: JSON.stringify(item),
            });
            forget(stackId, draftOwner, item.client_op_id);
            setPending(drafts(stackId, draftOwner).length);
            if (result.status === "conflict")
              setError(
                "A pending mask edit conflicts with newer work. Open Review & recovery.",
              );
          } catch {
            return;
          }
        }
        if (!stopped) refresh().catch(() => {});
      } finally {
        running = false;
      }
    };
    replay();
    window.addEventListener("online", replay);
    const timer = setInterval(replay, 5000);
    return () => {
      stopped = true;
      clearInterval(timer);
      window.removeEventListener("online", replay);
    };
  }, [stackId, draftOwner, refresh]);
  useEffect(() => {
    const update = () => {
      setOnline(navigator.onLine);
      if (navigator.onLine) refresh().catch(() => {});
    };
    window.addEventListener("online", update);
    window.addEventListener("offline", update);
    return () => {
      window.removeEventListener("online", update);
      window.removeEventListener("offline", update);
    };
  }, [refresh]);
  useEffect(() => {
    if (!stack) return;
    Promise.all([
      api(`/api/projects/${stack.project_id}/cascade/datasets`),
      api(`/api/projects/${stack.project_id}/models`),
      api("/api/projects"),
    ])
      .then(async ([ds, ms, ps]) => {
        setDatasets(ds);
        setModels(ms);
        const projects = await Promise.all(
          ps.map((p: any) => api(`/api/projects/${p.id}`)),
        );
        setAvailable(
          projects.flatMap((p) =>
            p.stacks.map((s: any) => ({ ...s, project: p.name })),
          ),
        );
      })
      .catch((e) => setError(String(e)));
  }, [stack?.project_id, catalogRevision]);
  const cellMap = useMemo(
    () => new Map<string, any>(state.cells.map((c: any) => [c.id, c])),
    [state.cells],
  );
  const boxes = useMemo(
    () =>
      state.items.filter(
        (i: any) =>
          i.kind === "box" &&
          !i.payload.deleted &&
          cellMap.has(i.payload.cell_id),
      ),
    [state.items, cellMap],
  );
  const filteredBoxes = useMemo(
    () =>
      boxes.filter(
        (b: any) =>
          !search ||
          `${cellMap.get(b.payload.cell_id)?.stable_id || ""} ${b.key}`
            .toLowerCase()
            .includes(search.toLowerCase()),
      ),
    [boxes, search, cellMap],
  );
  const pageCount = Math.max(1, Math.ceil(filteredBoxes.length / 50));
  const currentPage = Math.min(targetPage, pageCount - 1);
  const visibleBoxes = filteredBoxes.slice(
    currentPage * 50,
    (currentPage + 1) * 50,
  );
  const box = boxes.find((i: any) => i.key === selected);
  const plane = stack?.planes[planeIndex];
  const cell = state.cells.find((c: any) => c.id === box?.payload.cell_id);
  const settingItem = state.items.find((i: any) => i.kind === "settings");
  const settings = draftSettings || settingItem?.payload || defaults;
  const crops = useMemo(() => {
    if (!box) return [];
    const [a, b, c, d] = box.payload.xyxy.map((v: number, i: number) =>
      i < 2 ? Math.floor(v) - 16 : Math.ceil(v) + 16,
    );
    const count = (lo: number, hi: number) =>
      hi - lo <= cropSize
        ? 1
        : 1 +
          Math.ceil(
            (hi - lo - cropSize) / (cropSize - Math.min(64, cropSize / 4)),
          );
    if (count(a, c) * count(b, d) > 4096) return [];
    const starts = (lo: number, hi: number) => {
      if (hi - lo <= cropSize)
        return [lo - Math.floor((cropSize - (hi - lo)) / 2)];
      const arr = [];
      for (
        let x = lo;
        x <= hi - cropSize;
        x += cropSize - Math.min(64, cropSize / 4)
      )
        arr.push(x);
      if (arr[arr.length - 1] !== hi - cropSize) arr.push(hi - cropSize);
      return arr;
    };
    const xs = starts(a, c),
      ys = starts(b, d);
    if (xs.length * ys.length > 4096) return [];
    return ys.flatMap((y) =>
      xs.map((x) => ({ x, y, width: cropSize, height: cropSize })),
    );
  }, [box?.key, box?.version, cropSize]);
  const crop = crops[Math.min(cropIndex, crops.length - 1)];
  const center = box
    ? stack?.planes.findIndex((p: any) => p.id === box.payload.plane_id)
    : planeIndex;
  const triple = stack?.planes.slice(Math.max(0, center - 1), center + 2) || [];
  const refreshMasks = useCallback(async () => {
    const request = ++maskRequest.current;
    if (!stack || !crop || workspace !== "masks") return;
    const result = await Promise.all(
      triple
        .filter((p: any) => !p.missing)
        .map(async (p: any) => [
          p.id,
          (
            await api(
              `/api/stacks/${stackId}/annotations?plane_id=${p.id}&x=${crop.x}&y=${crop.y}&width=${crop.width}&height=${crop.height}`,
            )
          ).cells,
        ]),
    );
    if (request === maskRequest.current && activeStack.current === stackId)
      setAnnotations(Object.fromEntries(result));
  }, [
    stackId,
    stack?.id,
    center,
    crop?.x,
    crop?.y,
    crop?.width,
    state.revision,
    workspace,
  ]);
  useEffect(() => {
    refreshMasks().catch((e) => setError(String(e)));
  }, [refreshMasks]);
  async function action(fn: () => Promise<any>) {
    if (acting.current) return;
    acting.current = true;
    setBusy(true);
    setError("");
    try {
      await fn();
      await refresh();
    } catch (e: any) {
      setError(e.message || String(e));
    } finally {
      setBusy(false);
      acting.current = false;
    }
  }
  async function save(
    kind: string,
    key: string,
    payload: any,
    base?: number,
    requestId?: string,
  ) {
    const existing = state.items.find((i: any) => i.key === key);
    const body = {
      kind,
      base_version: base ?? existing?.version ?? 0,
      request_id: requestId || uid(),
      payload,
    };
    const draft = { key, body };
    localStorage.setItem(boxDraftKey, JSON.stringify(draft));
    try {
      const result = await api(
        `/api/stacks/${stackId}/cascade/items/${encodeURIComponent(key)}`,
        { method: "PUT", body: JSON.stringify(body) },
      );
      localStorage.removeItem(boxDraftKey);
      if (!replaying.current) {
        setUndoItems((items) => [
          ...items,
          {
            kind,
            key,
            before: existing?.payload || { ...result.payload, deleted: true },
            after: result.payload,
            version: result.version,
          },
        ]);
        setRedoItems([]);
      }
      setStatus("Saved");
      return result;
    } catch (e: any) {
      try {
        const parsed = JSON.parse(e.message);
        if (parsed.detail?.current)
          setConflict({ ...draft, current: parsed.detail.current });
      } catch {}
      throw e;
    }
  }
  async function op(type: string, payload: any) {
    const item = {
      client_op_id: uid(),
      base_revision: state.revision,
      op_type: type,
      payload,
    };
    remember(stackId!, draftOwner, item);
    setPending(drafts(stackId!, draftOwner).length);
    const r = await api(`/api/stacks/${stackId}/ops`, {
      method: "POST",
      body: JSON.stringify(item),
    });
    forget(stackId!, draftOwner, item.client_op_id);
    setPending(drafts(stackId!, draftOwner).length);
    if (r.status !== "applied")
      throw Error("Mask edit conflict. Open Review & recovery to resolve.");
    setUndoItems((items) => [...items, { kind: "operation", opId: r.op_id }]);
    setRedoItems([]);
    setState((s: any) => ({ ...s, revision: r.result_revision }));
    await refreshMasks();
  }
  async function undoRedo(redo = false) {
    const items = redo ? redoItems : undoItems;
    const item = items[items.length - 1];
    if (!item) return;
    replaying.current = true;
    try {
      let inverse;
      if (item.kind === "operation") {
        const result = await api(
          `/api/stacks/${stackId}/ops/${item.opId}/inverse`,
          { method: "POST", body: JSON.stringify({ client_op_id: uid() }) },
        );
        inverse = { ...item, opId: result.op_id };
      } else {
        const result = await save(
          item.kind,
          item.key,
          redo ? item.after : item.before,
          item.version,
        );
        inverse = { ...item, version: result.version };
        // Following edits of the same box must use the new version created by this inverse.
        const update = (entries: any[]) =>
          entries
            .slice(0, -1)
            .map((entry) =>
              entry.key === item.key
                ? { ...entry, version: result.version }
                : entry,
            );
        if (redo) setRedoItems(update);
        else setUndoItems(update);
      }
      if (item.kind === "operation") {
        if (redo) setRedoItems((entries) => entries.slice(0, -1));
        else setUndoItems((entries) => entries.slice(0, -1));
      }
      const advance = (entries: any[]) => [
        ...entries.map((entry) =>
          item.key && entry.key === item.key
            ? { ...entry, version: inverse.version }
            : entry,
        ),
        inverse,
      ];
      if (redo) setUndoItems(advance);
      else setRedoItems(advance);
    } finally {
      replaying.current = false;
    }
  }
  async function modifyBox(id: string, xyxy: number[], target_xy: number[]) {
    const original = boxes.find((item: any) => item.key === id);
    if (original)
      await save(
        "box",
        id,
        { ...original.payload, xyxy, target_xy },
        original.version,
      );
  }
  function rectDone(rect: number[]) {
    if (!plane) return;
    const clipped = [
      Math.max(0, Math.floor(rect[0])),
      Math.max(0, Math.floor(rect[1])),
      Math.min(plane.width, Math.ceil(rect[2])),
      Math.min(plane.height, Math.ceil(rect[3])),
    ];
    if (regionKind === "box") {
      setNewRect(clipped);
      setTool("point");
    } else
      action(() =>
        save("coverage", uid(), {
          plane_id: plane.id,
          xyxy: clipped,
          coverage_kind: regionKind,
        }),
      );
  }
  async function pointDone(point: number[]) {
    if (newRect) {
      const r = await save("box", editBox || uid(), {
        plane_id: plane.id,
        xyxy: newRect,
        target_xy: point,
        cell_id: editBox ? box.payload.cell_id : attach || undefined,
      });
      setSelected(r.key);
      setEditBox("");
      setNewRect(null);
      setTool("select");
    } else if (box) {
      await save("box", box.key, { ...box.payload, target_xy: point });
      setTool("select");
    }
  }
  function openBox(id: string) {
    setSelected(id);
    if (workspace === "boxes") setTool("select");
    setCropIndex(0);
    setView(null);
    const chosen = boxes.find((b: any) => b.key === id);
    if (chosen)
      setPlaneIndex(
        stack.planes.findIndex((p: any) => p.id === chosen.payload.plane_id),
      );
  }
  async function train() {
    const cfg = JSON.parse(advanced);
    const r = await api(`/api/projects/${stack.project_id}/cascade/jobs`, {
      method: "POST",
      body: JSON.stringify({
        action: `train_${stage}`,
        dataset_id: datasetId,
        init_from_model_id: parent || undefined,
        config: {
          ...cfg,
          size: stage === "detector" ? detectorOptions.size : maskOptions.size,
          width:
            stage === "detector" ? detectorOptions.width : maskOptions.width,
          detector_scale: stage === "detector" ? detectorOptions.scale : 1,
          topology_weight: stage === "segmenter" ? maskOptions.topology : 0,
          overlap: Math.min(
            64,
            (stage === "detector" ? detectorOptions.size : maskOptions.size) /
              4,
          ),
          depth: 3,
          epochs,
        },
      }),
    });
    setStatus(`Training job ${r.id}: ${r.status}`);
    setCatalogRevision((r) => r + 1);
  }
  async function infer(actionName: string) {
    const r = await api(`/api/projects/${stack.project_id}/cascade/jobs`, {
      method: "POST",
      body: JSON.stringify({
        action: actionName,
        stack_id: stackId,
        detector_id: detector || undefined,
        segmenter_id: segmenter || undefined,
      }),
    });
    setStatus(`Prediction job ${r.id}: ${r.status}`);
  }
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement)?.matches("input,textarea,select")) return;
      if (
        (e.ctrlKey || e.metaKey) &&
        (e.key.toLowerCase() === "z" || e.key.toLowerCase() === "y")
      ) {
        e.preventDefault();
        action(() => undoRedo(e.shiftKey || e.key.toLowerCase() === "y"));
        return;
      }
      if (dialog) return;
      if (
        (e.key === "Delete" || e.key === "Backspace") &&
        workspace === "boxes" &&
        box
      ) {
        e.preventDefault();
        action(() => save("box", box.key, { ...box.payload, deleted: true }));
        return;
      }
      if (e.key === "x") setShowMasks((v) => !v);
      if (e.key === "z") setOutlines((v) => !v);
      if (e.key === "Escape") {
        setNewRect(null);
        setTool("select");
      }
      if (e.key === "[") setPlaneIndex((i) => Math.max(0, i - 1));
      if (e.key === "]")
        setPlaneIndex((i) => Math.min((stack?.planes.length || 1) - 1, i + 1));
      if (/^[1-5]$/.test(e.key) && cell)
        action(() => op("grade", { cell_id: cell.id, grade: Number(e.key) }));
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [
    stack?.planes.length,
    cell?.id,
    state.revision,
    undoItems,
    redoItems,
    dialog,
    box,
    workspace,
  ]);
  if (!stack) return <p>{error || "Loading two-stage workspace…"}</p>;
  return (
    <div className="cascade-page image-first">
      <nav className="image-workspace-menu" aria-label="Workspace menu">
        <Link to={`/projects/${stack.project_id}`}>← Projects</Link>
        <button
          className={workspace === "boxes" ? "active" : ""}
          onClick={() => {
            setWorkspace("boxes");
            setTool("select");
          }}
        >
          WSI boxes
        </button>
        <button
          className={workspace === "masks" ? "active" : ""}
          onClick={() => {
            setWorkspace("masks");
            setTool("draw");
          }}
        >
          Three-plane masks
        </button>
        <button onClick={() => setDialog("Targets")}>Targets</button>
        <button onClick={() => setDialog("Stack setup")}>Setup</button>
        <button
          onClick={() => {
            setStage("detector");
            setParent("");
            setDialog("Train box detector");
          }}
        >
          Train detector
        </button>
        <button
          onClick={() => {
            setStage("segmenter");
            setParent("");
            setDialog("Train cell morphology");
          }}
        >
          Train morphology
        </button>
        <button onClick={() => setDialog("Run models")}>Predict</button>
        <button onClick={() => setDialog("Review")}>Review</button>
        <button onClick={() => setDialog("Help")}>Help</button>
        <span className="workspace-save-state">
          {!online
            ? "Offline"
            : pending
              ? `${pending} pending`
              : busy
                ? "Saving…"
                : "Saved"}
        </span>
      </nav>
      {dialog && (
        <WorkspaceDialog title={dialog} onClose={() => setDialog("")}>
          {dialog === "Stack setup" && (
            <div>
              {" "}
              <details open>
                <summary>Stack setup</summary>
                <label>
                  Donor ID
                  <input
                    value={settings.donor_id || ""}
                    onChange={(e) =>
                      setDraftSettings({
                        ...settings,
                        donor_id: e.target.value,
                      })
                    }
                  />
                </label>
                <label>
                  Split
                  <select
                    value={settings.split}
                    onChange={(e) =>
                      setDraftSettings({ ...settings, split: e.target.value })
                    }
                  >
                    {["train", "val", "test"].map((s) => (
                      <option key={s}>{s}</option>
                    ))}
                  </select>
                </label>
                <label>
                  <input
                    type="checkbox"
                    checked={!!settings.order_confirmed}
                    onChange={(e) =>
                      setDraftSettings({
                        ...settings,
                        order_confirmed: e.target.checked,
                      })
                    }
                  />
                  Plane order reviewed
                </label>
                <label>
                  <input
                    type="checkbox"
                    checked={!!settings.alignment_reviewed}
                    onChange={(e) =>
                      setDraftSettings({
                        ...settings,
                        alignment_reviewed: e.target.checked,
                      })
                    }
                  />
                  Images already aligned and reviewed
                </label>
                <label>
                  Pixel size x,y (µm; blank = unknown)
                  <input
                    placeholder="Unknown"
                    value={spacing ?? settings.pixel_size_um?.join(", ") ?? ""}
                    onChange={(e) => setSpacing(e.target.value)}
                  />
                </label>
                <label>
                  Ordered z positions (µm; blank = unknown)
                  <input
                    placeholder="Unknown"
                    value={zs ?? settings.z_um?.join(", ") ?? ""}
                    onChange={(e) => setZs(e.target.value)}
                  />
                </label>
                <label>
                  Depth interpretation
                  <select
                    value={settings.depth_mode}
                    onChange={(e) =>
                      setDraftSettings({
                        ...settings,
                        depth_mode: e.target.value,
                      })
                    }
                  >
                    {["unverified", "projection", "optical_3d"].map((s) => (
                      <option key={s}>{s}</option>
                    ))}
                  </select>
                </label>
                <button
                  disabled={busy}
                  onClick={() =>
                    action(async () => {
                      await save("settings", "settings", {
                        ...settings,
                        pixel_size_um:
                          spacing === null
                            ? settings.pixel_size_um
                            : spacing.trim()
                              ? spacing.split(",").map(Number)
                              : null,
                        z_um:
                          zs === null
                            ? settings.z_um
                            : zs.trim()
                              ? zs.split(",").map(Number)
                              : null,
                      });
                      setDraftSettings(null);
                      setSpacing(null);
                      setZs(null);
                    })
                  }
                >
                  Save setup
                </button>
              </details>
            </div>
          )}
          {dialog === "Targets" && (
            <div>
              {" "}
              <h3>
                Target cells <small>{boxes.length}</small>
              </h3>
              <label className="cascade-search">
                Find a target
                <input
                  type="search"
                  placeholder="Cell ID or box ID"
                  value={search}
                  onChange={(e) => {
                    setSearch(e.target.value);
                    setTargetPage(0);
                  }}
                />
              </label>
              <div className="cell-list cascade-targets">
                {visibleBoxes.map((b: any) => (
                  <button
                    key={b.key}
                    className={selected === b.key ? "active" : ""}
                    onClick={() => openBox(b.key)}
                  >
                    {cellMap.get(b.payload.cell_id)?.stable_id || b.key} · plane{" "}
                    {stack.planes.findIndex(
                      (p: any) => p.id === b.payload.plane_id,
                    ) + 1}
                  </button>
                ))}
                {!filteredBoxes.length && (
                  <p className="help">
                    {boxes.length
                      ? "No matching targets."
                      : "Draw your first cell box and mark its target point."}
                  </p>
                )}
              </div>
              {pageCount > 1 && (
                <div className="cascade-pagination" aria-label="Target pages">
                  <button
                    disabled={!currentPage}
                    onClick={() => setTargetPage(currentPage - 1)}
                  >
                    Previous
                  </button>
                  <span>
                    {currentPage + 1} / {pageCount}
                  </span>
                  <button
                    disabled={currentPage + 1 >= pageCount}
                    onClick={() => setTargetPage(currentPage + 1)}
                  >
                    Next
                  </button>
                </div>
              )}
              {cell && (
                <>
                  <strong>{cell.stable_id}</strong>
                  <p>One grade for the linked cell</p>
                  <div className="toolbar">
                    {[0, 1, 2, 3, 4, 5].map((g) => (
                      <button
                        key={g}
                        className={cell.grade === g ? "active" : ""}
                        onClick={() =>
                          action(() =>
                            op("grade", { cell_id: cell.id, grade: g }),
                          )
                        }
                      >
                        Q{g}
                      </button>
                    ))}
                  </div>
                  <p className="help">
                    5: trusted outline; 4: weaker outline; 3: presence; 2/0:
                    ignored; 1: rejected target.
                  </p>
                  <button
                    onClick={() =>
                      action(() =>
                        save("box", box.key, { ...box.payload, deleted: true }),
                      )
                    }
                  >
                    Remove selected box
                  </button>
                </>
              )}
              <label>
                New box belongs to
                <select
                  value={attach}
                  onChange={(e) => setAttach(e.target.value)}
                >
                  <option value="">A new cell</option>
                  {state.cells.map((c: any) => (
                    <option key={c.id} value={c.id}>
                      {c.stable_id}
                    </option>
                  ))}
                </select>
              </label>
              <p>
                <Link to={`/stacks/${stackId}`}>
                  Full workspace · merge, split, same-cell and review
                </Link>
              </p>
              <details>
                <summary>Box history & recovery</summary>
                <button
                  onClick={() =>
                    action(async () =>
                      setEvents(
                        await api(`/api/stacks/${stackId}/cascade/history`),
                      ),
                    )
                  }
                >
                  Load history
                </button>
                {events.map((ev) => (
                  <div key={ev.id}>
                    <small>
                      {ev.key} · v{ev.version}
                    </small>
                    <button
                      onClick={() =>
                        action(async () => {
                          const item = state.items.find(
                            (i: any) => i.key === ev.key,
                          );
                          await save(
                            item.kind,
                            item.key,
                            ev.before || { ...item.payload, deleted: true },
                          );
                        })
                      }
                    >
                      Restore before this edit
                    </button>
                  </div>
                ))}
              </details>
              <button
                onClick={() =>
                  action(async () => {
                    const raw = localStorage.getItem(boxDraftKey);
                    if (!raw) throw Error("No pending box edit");
                    const d = JSON.parse(raw);
                    await save(
                      d.body.kind,
                      d.key,
                      d.body.payload,
                      d.body.base_version,
                      d.body.request_id,
                    );
                  })
                }
              >
                Retry pending box save
              </button>
            </div>
          )}
          {dialog === "Help" && (
            <div>
              <h3>Bounding boxes</h3>
              <p>
                Right-click one corner, move to the opposite corner, and
                right-click again. Left-click the cell body to set its target.
                Repeat without choosing a tool. Draw box also supports
                left-drag.
              </p>
              <p>
                Click a box to select it; click outside to deselect. Drag a
                selected box to move it or a corner to resize it. Drag the cross
                to move the target. Backspace or Delete removes the selected
                box. Drag empty image space to pan.
              </p>
              <h3>Mask editing</h3>
              <p>
                Right-click to start an outline and return to its start to close
                it. Use Erase to remove structure and Branch to trace thin
                processes. Select a target in the Targets menu before drawing.
              </p>
              <p>
                Undo: Ctrl+Z. Redo: Ctrl+Shift+Z or Ctrl+Y. X toggles masks and
                Z toggles outlines. One quality grade applies to the linked
                cell.
              </p>
              <h3>Training labels</h3>
              <p>
                Grade 5 trusts the outline, 4 gives weaker outline supervision,
                3 records presence, 2 and 0 are ignored, and 1 rejects the
                target. Mark completed regions explicitly. Review plane order
                and alignment before training across depth.
              </p>
            </div>
          )}
          {(dialog === "Train box detector" ||
            dialog === "Train cell morphology") && (
            <>
              {" "}
              <section className="card">
                <h3>
                  {stage === "detector"
                    ? "WSI cell detection"
                    : "Single-cell morphology across three planes"}
                </h3>
                <p>
                  Freeze labels first. Training requires independent training
                  and validation donors. Missing physical spacing is allowed;
                  alignment review is required for triplets.
                </p>
                <details>
                  <summary>Choose stacks and freeze a dataset</summary>
                  {available.map((s) => (
                    <label key={s.id}>
                      <input
                        type="checkbox"
                        checked={chosenStacks.includes(s.id)}
                        onChange={(e) =>
                          setChosenStacks((v) =>
                            e.target.checked
                              ? [...v, s.id]
                              : v.filter((id) => id !== s.id),
                          )
                        }
                      />
                      {s.project} / {s.name}
                    </label>
                  ))}
                  <button
                    disabled={!chosenStacks.length || busy}
                    onClick={() =>
                      action(async () => {
                        const r = await api(
                          `/api/projects/${stack.project_id}/cascade/datasets`,
                          {
                            method: "POST",
                            body: JSON.stringify({ stack_ids: chosenStacks }),
                          },
                        );
                        setDatasetId(r.id);
                        setStatus("Dataset frozen: " + r.id);
                        setCatalogRevision((v) => v + 1);
                      })
                    }
                  >
                    Freeze dataset
                  </button>
                </details>
                <div className="toolbar">
                  <select
                    aria-label="Frozen dataset"
                    value={datasetId}
                    onChange={(e) => setDatasetId(e.target.value)}
                  >
                    <option value="">Select frozen dataset</option>
                    {datasets.map((d) => (
                      <option key={d.id} value={d.id}>
                        {d.id.slice(0, 12)} · {d.stacks.length} stacks
                      </option>
                    ))}
                  </select>
                  <select
                    aria-label="Parent model"
                    value={parent}
                    onChange={(e) => setParent(e.target.value)}
                  >
                    <option value="">Train from scratch</option>
                    {models
                      .filter((m) => m.architecture === "cascade_" + stage)
                      .map((m) => (
                        <option key={m.id} value={m.id}>
                          Fine-tune {m.name}
                        </option>
                      ))}
                  </select>
                  <label>
                    Epochs
                    <input
                      type="number"
                      min="1"
                      value={epochs}
                      onChange={(e) => setEpochs(+e.target.value)}
                    />
                  </label>
                </div>
                {stage === "detector" ? (
                  <fieldset>
                    <legend>Slide sampling and detection</legend>
                    <label>
                      Tile size (pixels)
                      <input
                        type="number"
                        min="32"
                        step="8"
                        value={detectorOptions.size}
                        onChange={(e) =>
                          setDetectorOptions({
                            ...detectorOptions,
                            size: +e.target.value,
                          })
                        }
                      />
                    </label>
                    <label>
                      Native pixels per input pixel
                      <input
                        type="number"
                        min="1"
                        value={detectorOptions.scale}
                        onChange={(e) =>
                          setDetectorOptions({
                            ...detectorOptions,
                            scale: +e.target.value,
                          })
                        }
                      />
                    </label>
                    <label>
                      Detector width
                      <select
                        value={detectorOptions.width}
                        onChange={(e) =>
                          setDetectorOptions({
                            ...detectorOptions,
                            width: +e.target.value,
                          })
                        }
                      >
                        {[16, 32, 64].map((w) => (
                          <option key={w}>{w}</option>
                        ))}
                      </select>
                    </label>
                    <p>
                      Uses cell boxes, target points and detector-complete
                      regions. Validation checks target recall and precision.
                    </p>
                  </fieldset>
                ) : (
                  <fieldset>
                    <legend>Native-resolution target masks</legend>
                    <label>
                      Crop size per plane
                      <input
                        type="number"
                        min="32"
                        step="8"
                        value={maskOptions.size}
                        onChange={(e) =>
                          setMaskOptions({
                            ...maskOptions,
                            size: +e.target.value,
                          })
                        }
                      />
                    </label>
                    <label>
                      Segmentation width
                      <select
                        value={maskOptions.width}
                        onChange={(e) =>
                          setMaskOptions({
                            ...maskOptions,
                            width: +e.target.value,
                          })
                        }
                      >
                        {[16, 32, 64].map((w) => (
                          <option key={w}>{w}</option>
                        ))}
                      </select>
                    </label>
                    <label>
                      Thin-branch connectivity weight
                      <input
                        type="number"
                        min="0"
                        step=".05"
                        value={maskOptions.topology}
                        onChange={(e) =>
                          setMaskOptions({
                            ...maskOptions,
                            topology: +e.target.value,
                          })
                        }
                      />
                    </label>
                    <p>
                      Three aligned focal planes, one prompted cell and three
                      masks. Uses reviewed mask coverage, whole-cell grades and
                      supplied soma labels. Oversized cells use linked crops at
                      native resolution.
                    </p>
                  </fieldset>
                )}
                <details>
                  <summary>Advanced training settings (JSON)</summary>
                  <textarea
                    rows={5}
                    value={advanced}
                    onChange={(e) => setAdvanced(e.target.value)}
                  />
                </details>
                <button
                  disabled={busy || !datasetId}
                  onClick={() => action(train)}
                >
                  Queue training
                </button>{" "}
                <Link to={`/projects/${stack.project_id}/jobs`}>
                  Jobs, logs & models
                </Link>
              </section>
            </>
          )}
          {dialog === "Run models" && (
            <>
              {" "}
              <section className="card">
                <h3>Run trained models</h3>
                <select
                  aria-label="Detector checkpoint"
                  value={detector}
                  onChange={(e) => setDetector(e.target.value)}
                >
                  <option value="">Select detector</option>
                  {models
                    .filter((m) => m.architecture === "cascade_detector")
                    .map((m) => (
                      <option key={m.id} value={m.id}>
                        {m.name}
                      </option>
                    ))}
                </select>
                <select
                  aria-label="Segmenter checkpoint"
                  value={segmenter}
                  onChange={(e) => setSegmenter(e.target.value)}
                >
                  <option value="">Select morphology model</option>
                  {models
                    .filter((m) => m.architecture === "cascade_segmenter")
                    .map((m) => (
                      <option key={m.id} value={m.id}>
                        {m.name}
                      </option>
                    ))}
                </select>
                <button
                  disabled={!detector || busy}
                  onClick={() => action(() => infer("detect"))}
                >
                  Detect stack boxes
                </button>
                <button
                  disabled={!segmenter || busy}
                  onClick={() => action(() => infer("segment"))}
                >
                  Segment reviewed target boxes
                </button>
                <button
                  disabled={!detector || !segmenter || busy}
                  onClick={() => action(() => infer("predict_stack"))}
                >
                  Run both models
                </button>
                <p className="help">
                  Jobs stream source pixels. Predictions stay separate from
                  human labels.
                </p>
              </section>
            </>
          )}
          {dialog === "Review" && (
            <>
              {" "}
              <CascadeReview
                stack={stack}
                state={state}
                onChanged={() => {
                  refresh();
                  refreshMasks();
                }}
              />
              <ReviewPanel
                stackId={stackId!}
                projectId={stack.project_id}
                revision={state.revision}
                onChanged={() => {
                  refresh();
                  refreshMasks();
                }}
              />
            </>
          )}
        </WorkspaceDialog>
      )}

      <main className="cascade-main">
        {error && (
          <div className="workspace-error" role="alert">
            {error}
            <button onClick={() => setError("")}>Dismiss</button>
          </div>
        )}
        <div className="edit-history-toolbar">
          <button
            disabled={busy || !undoItems.length}
            onClick={() => action(() => undoRedo())}
          >
            Undo
          </button>
          <button
            disabled={busy || !redoItems.length}
            onClick={() => action(() => undoRedo(true))}
          >
            Redo
          </button>
        </div>
        {conflict && (
          <section className="card">
            <h3>Concurrent edit</h3>
            <p>Review both versions before choosing.</p>
            <div className="cascade-conflict">
              <pre>{JSON.stringify(conflict.current.payload, null, 2)}</pre>
              <pre>{JSON.stringify(conflict.body.payload, null, 2)}</pre>
            </div>
            <button
              onClick={() => {
                localStorage.removeItem(boxDraftKey);
                setConflict(null);
              }}
            >
              Keep current
            </button>
            <button
              onClick={() =>
                action(async () => {
                  await save(
                    conflict.body.kind,
                    conflict.key,
                    conflict.body.payload,
                    conflict.current.version,
                  );
                  setConflict(null);
                })
              }
            >
              Apply my reviewed version
            </button>
          </section>
        )}
        {workspace === "masks" && (
          <div className="toolbar">
            <label>
              Crop size (native px)
              <input
                type="number"
                min="32"
                max="4096"
                step="8"
                value={cropSize}
                onChange={(e) => {
                  const v = Number(e.target.value);
                  if (v >= 32 && v <= 4096 && v % 8 === 0) {
                    setCropSize(v);
                    setCropIndex(0);
                  }
                }}
              />
            </label>
            <button
              aria-pressed={showMasks}
              className={showMasks ? "active" : ""}
              onClick={() => setShowMasks((v) => !v)}
            >
              Masks (X)
            </button>
            <button
              aria-pressed={outlines}
              className={outlines ? "active" : ""}
              onClick={() => setOutlines((v) => !v)}
            >
              Outlines (Z)
            </button>
            {workspace === "masks" && (
              <button
                aria-pressed={neighbors}
                onClick={() => setNeighbors((v) => !v)}
              >
                {neighbors
                  ? "Focus on center plane"
                  : "Show neighboring planes"}
              </button>
            )}
          </div>
        )}
        {workspace === "boxes" ? (
          <>
            <div className="toolbar">
              <select
                aria-label="Rectangle type"
                value={regionKind}
                onChange={(e) => setRegionKind(e.target.value)}
              >
                <option value="box">Cell box</option>
                <option value="detector_complete">
                  All target-cell boxes annotated
                </option>
                <option value="background">Known background</option>
                <option value="uncertain">Uncertain area</option>
              </select>
              <button
                onClick={() => {
                  setEditBox("");
                  setTool("box");
                  setNewRect(null);
                }}
              >
                Draw box
              </button>
              <button onClick={() => setTool("select")}>Select / move</button>
              <button
                disabled={!box || busy}
                onClick={() =>
                  action(() =>
                    save("box", box.key, { ...box.payload, deleted: true }),
                  )
                }
              >
                Delete
              </button>
              <button
                disabled={!box}
                onClick={() => {
                  setEditBox(box.key);
                  setRegionKind("box");
                  setTool("box");
                }}
              >
                Redraw
              </button>
              <button disabled={!box} onClick={() => setTool("point")}>
                Move target point
              </button>
            </div>
            {newRect && (
              <span className="target-hint">Click the target cell</span>
            )}
            <label>
              Focal plane
              <select
                aria-label="Box focal plane"
                value={planeIndex}
                onChange={(e) => setPlaneIndex(+e.target.value)}
              >
                {stack.planes.map((p: any, i: number) => (
                  <option key={p.id} value={i}>
                    {i + 1} · {p.filename || "missing"}
                  </option>
                ))}
              </select>
            </label>
            <div className="cascade-view">
              {plane && !plane.missing ? (
                <AnnotationCanvas
                  planeId={plane.id}
                  width={plane.width}
                  height={plane.height}
                  levels={plane.levels}
                  mode={tool}
                  readOnly={busy}
                  cells={EMPTY}
                  selectedIds={EMPTY}
                  showMasks={false}
                  showOutlines={false}
                  fillOpacity={0.3}
                  boxes={[
                    ...boxes
                      .filter((b: any) => b.payload.plane_id === plane.id)
                      .map((b: any) => ({ id: b.key, ...b.payload })),
                    ...(newRect
                      ? [{ id: "draft", xyxy: newRect, color: "#80ff80" }]
                      : []),
                  ]}
                  selectedBoxId={selected}
                  quickBoxes
                  onBoxDrawStart={() => {
                    setNewRect(null);
                    setEditBox("");
                    setSelected("");
                    setRegionKind("box");
                    setTool("select");
                  }}
                  onBoxSelect={openBox}
                  onBoxChange={(id, bounds, target) =>
                    action(() => modifyBox(id, bounds, target))
                  }
                  onBoxComplete={rectDone}
                  onPoint={(p) => action(() => pointDone(p))}
                  coverage={state.items
                    .filter(
                      (r: any) =>
                        r.kind === "coverage" &&
                        r.payload.plane_id === plane.id &&
                        !r.payload.deleted,
                    )
                    .map((r: any) => ({
                      x: r.payload.xyxy[0],
                      y: r.payload.xyxy[1],
                      width: r.payload.xyxy[2] - r.payload.xyxy[0],
                      height: r.payload.xyxy[3] - r.payload.xyxy[1],
                      kind: r.payload.coverage_kind,
                    }))}
                  onSelect={() => {}}
                  onLoopComplete={() => {}}
                  onBranchComplete={() => {}}
                />
              ) : (
                <p>Missing plane; select another plane.</p>
              )}
            </div>
          </>
        ) : (
          <>
            {!box || !crop ? (
              <p>
                {box
                  ? "This box requires too many crops. Review its extent or increase crop size."
                  : "Select a target box to open its three focal planes."}
              </p>
            ) : (
              <>
                <div className="toolbar">
                  {(
                    ["draw", "erase", "branch", "soma", "select"] as ToolMode[]
                  ).map((t) => (
                    <button
                      key={t}
                      className={tool === t ? "active" : ""}
                      onClick={() => setTool(t)}
                    >
                      {t}
                    </button>
                  ))}
                  <label>
                    Branch radius (px)
                    <input
                      type="number"
                      min=".5"
                      max="100"
                      step=".5"
                      value={radius}
                      onChange={(e) => setRadius(+e.target.value)}
                    />
                  </label>
                  <label>
                    Linked crop
                    <select
                      value={Math.min(cropIndex, crops.length - 1)}
                      onChange={(e) => {
                        setCropIndex(+e.target.value);
                        setView(null);
                      }}
                    >
                      {crops.map((c, i) => (
                        <option key={i} value={i}>
                          {i + 1}/{crops.length} · ({c.x},{c.y})
                        </option>
                      ))}
                    </select>
                  </label>
                </div>
                <div
                  className={`cascade-triplet ${neighbors ? "" : "center-only"}`}
                >
                  {(neighbors
                    ? [center - 1, center, center + 1]
                    : [center]
                  ).map((index) => {
                    const p = stack.planes[index];
                    if (!p || p.missing)
                      return (
                        <div className="cascade-plane" key={index}>
                          Missing focal plane
                        </div>
                      );
                    return (
                      <section
                        className={`cascade-plane ${index === center ? "center-plane" : "neighbor-plane"}`}
                        key={p.id}
                      >
                        <h4>
                          {index + 1} ·{" "}
                          {index === center
                            ? "Center"
                            : index < center
                              ? "Previous"
                              : "Next"}{" "}
                          · z={settings.z_um?.[index] ?? "unknown"}
                        </h4>
                        <div className="cascade-crop">
                          <AnnotationCanvas
                            planeId={p.id}
                            width={p.width}
                            height={p.height}
                            levels={p.levels}
                            mode={tool}
                            readOnly={busy}
                            cells={annotations[p.id] || EMPTY}
                            selectedIds={[cell.id]}
                            showMasks={showMasks}
                            showOutlines={outlines}
                            fillOpacity={0.4}
                            region={crop}
                            syncView={index === center ? undefined : view}
                            onViewport={
                              index === center
                                ? (next) =>
                                    setView((old: any) =>
                                      old &&
                                      ["x", "y", "width", "height"].every(
                                        (key) =>
                                          Math.abs(
                                            old[key] - (next as any)[key],
                                          ) < 0.05,
                                      )
                                        ? old
                                        : next,
                                    )
                                : undefined
                            }
                            branchRadius={radius}
                            onSelect={() => {}}
                            boxes={[
                              {
                                id: box.key,
                                xyxy: box.payload.xyxy,
                                target_xy: box.payload.target_xy,
                              },
                            ]}
                            selectedBoxId={box.key}
                            onLoopComplete={(points) =>
                              action(() =>
                                op(
                                  tool === "erase"
                                    ? "erase"
                                    : tool === "soma"
                                      ? "soma"
                                      : "add_to_cell",
                                  {
                                    cell_id: cell.id,
                                    plane_id: p.id,
                                    points: points.map((q) => [q.x, q.y]),
                                  },
                                ),
                              )
                            }
                            onBranchComplete={(points, r) =>
                              action(() =>
                                op("branch_trace", {
                                  cell_id: cell.id,
                                  plane_id: p.id,
                                  centerline: points.map((q) => [q.x, q.y]),
                                  radii: points.map(() => r),
                                }),
                              )
                            }
                          />
                        </div>
                        <button
                          onClick={() =>
                            action(() =>
                              save("review", `review:${cell.id}:${p.id}`, {
                                cell_id: cell.id,
                                plane_id: p.id,
                                complete: true,
                                absent: false,
                              }),
                            )
                          }
                        >
                          Mark complete
                        </button>
                        <button
                          onClick={() =>
                            action(() =>
                              save("review", `review:${cell.id}:${p.id}`, {
                                cell_id: cell.id,
                                plane_id: p.id,
                                complete: true,
                                absent: true,
                              }),
                            )
                          }
                        >
                          Mark absent
                        </button>
                      </section>
                    );
                  })}
                </div>
              </>
            )}
          </>
        )}
      </main>
    </div>
  );
}
