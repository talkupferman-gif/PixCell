import { useEffect, useState } from "react";
import { api, uid } from "../lib/api";
import AnnotationCanvas from "./AnnotationCanvas";

export default function CascadeReview({
  stack,
  state,
  onChanged,
}: {
  stack: any;
  state: any;
  onChanged: () => void;
}) {
  const [jobs, setJobs] = useState<any[]>([]),
    [job, setJob] = useState(""),
    [rows, setRows] = useState<any[]>([]),
    [kind, setKind] = useState(""),
    [offset, setOffset] = useState(0);
  const [preview, setPreview] = useState<any>(null),
    [error, setError] = useState(""),
    [target, setTarget] = useState(""),
    [grade, setGrade] = useState(3),
    [busy, setBusy] = useState(false);
  const refresh = async () =>
    setJobs(await api(`/api/stacks/${stack.id}/cascade/jobs`));
  useEffect(() => {
    refresh().catch((e) => setError(String(e)));
    const t = setInterval(() => refresh().catch(() => {}), 6000);
    return () => clearInterval(t);
  }, [stack.id]);
  useEffect(() => {
    setPreview(null);
    if (!job) {
      setRows([]);
      return;
    }
    api(
      `/api/stacks/${stack.id}/cascade/jobs/${job}/results?offset=${offset}&limit=20`,
    )
      .then((r) => {
        setRows(r.rows);
        setKind(r.kind);
      })
      .catch((e) => setError(String(e)));
  }, [job, offset]);
  async function action(f: () => Promise<any>) {
    setBusy(true);
    setError("");
    try {
      await f();
      onChanged();
    } catch (e: any) {
      setError(e.message || String(e));
    } finally {
      setBusy(false);
    }
  }
  async function acceptBox(row: any) {
    const p = stack.planes.find((p: any) => p.id === row.plane_id);
    const r = row.xyxy;
    await api(
      `/api/stacks/${stack.id}/cascade/items/proposal:${job}:${row.id}`,
      {
        method: "PUT",
        body: JSON.stringify({
          kind: "box",
          base_version: 0,
          request_id: uid(),
          payload: {
            plane_id: row.plane_id,
            xyxy: [
              Math.max(0, r[0]),
              Math.max(0, r[1]),
              Math.min(p.width, r[2]),
              Math.min(p.height, r[3]),
            ],
            target_xy: row.target_xy,
            cell_id: target || undefined,
            origin: "accepted_suggestion",
          },
        }),
      },
    );
  }
  return (
    <section className="card">
      <h3>Review model proposals</h3>
      <p>
        Orange overlays are model output. Acceptance adds a human-reviewed
        label; it never marks a plane complete automatically.
      </p>
      {error && <p role="alert">{error}</p>}
      <select
        aria-label="Prediction results"
        value={job}
        onChange={(e) => {
          setJob(e.target.value);
          setOffset(0);
        }}
      >
        <option value="">Select completed prediction job</option>
        {jobs.map((j) => (
          <option key={j.id} value={j.id} disabled={j.status !== "completed"}>
            {j.action} · {j.id.slice(0, 8)} · {j.status}
          </option>
        ))}
      </select>
      <label>
        Attach accepted proposal to
        <select value={target} onChange={(e) => setTarget(e.target.value)}>
          <option value="">Its existing target, or a new cell</option>
          {state.cells.map((c: any) => (
            <option key={c.id} value={c.id}>
              {c.stable_id}
            </option>
          ))}
        </select>
      </label>
      <label>
        Mask acceptance grade
        <select value={grade} onChange={(e) => setGrade(+e.target.value)}>
          {[0, 1, 2, 3, 4, 5].map((v) => (
            <option key={v}>{v}</option>
          ))}
        </select>
      </label>
      <div className="cell-list">
        {rows.map((r) => (
          <div key={r.id}>
            <button onClick={() => setPreview(r)}>
              {r.id.slice(0, 12)} · plane{" "}
              {(r.plane_index ?? r.center_plane) + 1}
              {r.touches_source_boundary ? " · boundary review" : ""}
            </button>
            {kind === "boxes" ? (
              <button
                disabled={busy}
                onClick={() => action(() => acceptBox(r))}
              >
                Accept box (initial grade 0)
              </button>
            ) : (
              <button
                disabled={busy}
                onClick={() =>
                  action(() =>
                    api(
                      `/api/stacks/${stack.id}/cascade/jobs/${job}/fragments/${r.id}/accept`,
                      {
                        method: "POST",
                        body: JSON.stringify({
                          cell_id: target || null,
                          grade,
                          expected_revision: state.revision,
                          request_id: uid(),
                        }),
                      },
                    ),
                  )
                }
              >
                Accept this mask crop
              </button>
            )}
          </div>
        ))}
      </div>
      <button
        disabled={!offset}
        onClick={() => setOffset((n) => Math.max(0, n - 20))}
      >
        Previous results
      </button>
      <button
        disabled={rows.length < 20}
        onClick={() => setOffset((n) => n + 20)}
      >
        Next results
      </button>
      {preview && (
        <div className="cascade-triplet">
          {(kind === "boxes"
            ? [preview.plane_index]
            : preview.plane_indices
          ).map((zi: number | null, k: number) => {
            const p = zi === null ? null : stack.planes[zi];
            if (!p || p.missing) return <p key={k}>Missing plane</p>;
            const rect =
              kind === "boxes"
                ? {
                    x: preview.xyxy[0],
                    y: preview.xyxy[1],
                    width: preview.xyxy[2] - preview.xyxy[0],
                    height: preview.xyxy[3] - preview.xyxy[1],
                  }
                : {
                    x: preview.origin_xy[0],
                    y: preview.origin_xy[1],
                    width: preview.size,
                    height: preview.size,
                  };
            const cells =
              kind === "boxes"
                ? []
                : [
                    {
                      id: preview.id,
                      color: "#ffab40",
                      mask: {
                        ...rect,
                        suggestion_url: `/api/stacks/${stack.id}/cascade/jobs/${job}/fragments/${preview.id}/planes/${p.id}`,
                      },
                    },
                  ];
            return (
              <div className="cascade-crop" key={p.id}>
                <AnnotationCanvas
                  readOnly
                  planeId={p.id}
                  width={p.width}
                  height={p.height}
                  levels={p.levels}
                  mode="select"
                  region={rect}
                  cells={cells}
                  selectedIds={[]}
                  showMasks
                  showOutlines
                  fillOpacity={0.4}
                  boxes={
                    kind === "boxes"
                      ? [{ ...preview, id: preview.id, color: "#ffab40" }]
                      : []
                  }
                  onSelect={() => {}}
                  onLoopComplete={() => {}}
                  onBranchComplete={() => {}}
                />
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
