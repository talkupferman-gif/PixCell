import { useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, getToken } from "../lib/api";

type StackSummary = { id: string; name: string; plane_count: number };
type ProjectView = {
  id: string;
  name: string;
  workflow?: string;
  stacks: StackSummary[];
};
type MethodCard = {
  id: string;
  summary: string;
  requires_checkpoint: boolean;
  output: string;
};
type CellRow = {
  cell_id: string;
  mask_voxels: number;
  measurement_status: string | null;
  process_length_um: string | null;
  branch_points: string | null;
};
type RunState = {
  status: { status: string; error?: string; cells?: number; dataset_type?: string; method?: string };
  cells: CellRow[];
  stack?: StackSummary;
  note?: string;
};

async function fetchPng(url: string): Promise<string> {
  const token = getToken();
  const res = await fetch(url, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
  if (!res.ok) throw new Error(await res.text());
  return URL.createObjectURL(await res.blob());
}

export default function InstanceWorkflowPage() {
  const { projectId } = useParams();
  const [project, setProject] = useState<ProjectView | null>(null);
  const [methods, setMethods] = useState<MethodCard[]>([]);
  const [stackId, setStackId] = useState("");
  const [plane, setPlane] = useState(0);
  const [method, setMethod] = useState("dapi_seeded_zlink");
  const [allowReal, setAllowReal] = useState(false);
  const [reviewer, setReviewer] = useState("");
  const [evidence, setEvidence] = useState("");
  const [run, setRun] = useState<RunState | null>(null);
  const [plainUrl, setPlainUrl] = useState("");
  const [overlayUrl, setOverlayUrl] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const stacks: StackSummary[] = project?.stacks || [];
  const selected = useMemo(
    () => stacks.find((stack) => stack.id === stackId) || stacks[0],
    [stacks, stackId],
  );
  const selectedMethod = methods.find((item) => item.id === method);

  async function refreshProject() {
    const next = await api<ProjectView>(`/api/projects/${projectId}`);
    setProject(next);
    if (!stackId && next.stacks?.[0]) setStackId(next.stacks[0].id);
  }

  async function refreshRun(id = selected?.id) {
    if (!id) return;
    setRun(await api<RunState>(`/api/projects/${projectId}/stacks/${id}/instance-run`));
  }

  useEffect(() => {
    refreshProject().catch((err: Error) => setError(err.message));
    api<{ methods: MethodCard[] }>("/api/instance/catalog")
      .then((payload) => setMethods(payload.methods))
      .catch((err: Error) => setError(err.message));
  }, [projectId]);

  useEffect(() => {
    if (!selected) return;
    setPlane(0);
    refreshRun(selected.id).catch((err: Error) => setError(err.message));
  }, [selected?.id]);

  useEffect(() => {
    if (run?.status.status !== "running" || !selected) return;
    const timer = window.setInterval(() => {
      refreshRun(selected.id).catch((err: Error) => setError(err.message));
    }, 1500);
    return () => window.clearInterval(timer);
  }, [run?.status.status, selected?.id]);

  useEffect(() => {
    if (!selected || !projectId) return;
    let cancelled = false;
    let plain = "";
    let overlay = "";
    const base = `/api/projects/${projectId}/stacks/${selected.id}/instance-overlay?plane_index=${plane}`;
    Promise.all([fetchPng(`${base}&proposals=false`), fetchPng(`${base}&proposals=true`)])
      .then(([nextPlain, nextOverlay]) => {
        if (cancelled) {
          URL.revokeObjectURL(nextPlain);
          URL.revokeObjectURL(nextOverlay);
          return;
        }
        plain = nextPlain;
        overlay = nextOverlay;
        setPlainUrl(nextPlain);
        setOverlayUrl(nextOverlay);
      })
      .catch((err: Error) => setError(err.message));
    return () => {
      cancelled = true;
      if (plain) URL.revokeObjectURL(plain);
      if (overlay) URL.revokeObjectURL(overlay);
    };
  }, [projectId, selected?.id, plane, run?.status.status]);

  async function startRun() {
    if (!selected) return;
    setBusy(true);
    setError("");
    try {
      await api(`/api/projects/${projectId}/stacks/${selected.id}/instance-run`, {
        method: "POST",
        body: JSON.stringify({
          method,
          allow_real_tissue: allowReal,
          depth_reviewer: reviewer,
          depth_evidence: evidence,
        }),
      });
      await refreshRun(selected.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  if (!project) return <main className="flow-page">{error || "Loading project…"}</main>;
  if (project.workflow !== "instance_masks") {
    return (
      <main className="flow-page">
        <Link to={`/projects/${projectId}`}>← {project.name}</Link>
        <p>This project uses the two-model workflow.</p>
      </main>
    );
  }

  return (
    <main className="flow-page instance-workflow">
      <Link to={`/projects/${projectId}`}>← {project.name}</Link>
      <h1>Instance-mask workflow</h1>
      <p className="help">
        This page previews full-morphology proposal masks on converted LIF stacks. The two-model
        boxes and crops workflow stays the default for SVS projects and cannot produce these
        instance masks.
      </p>
      {error && <div role="alert">{error}</div>}

      <section className="workflow-choices instance-methods">
        {methods.map((item) => (
          <button
            key={item.id}
            type="button"
            className={item.id === method ? "card selected" : "card"}
            onClick={() => setMethod(item.id)}
          >
            <strong>{item.id === "dapi_seeded_zlink" ? "DAPI-seeded z-link" : "Volume reconstruction"}</strong>
            <span>{item.summary}</span>
          </button>
        ))}
      </section>

      <section className="card instance-controls">
        <label>
          Converted stack
          <select value={selected?.id || ""} onChange={(e) => setStackId(e.target.value)}>
            {stacks.map((stack) => (
              <option key={stack.id} value={stack.id}>
                {stack.name} · {stack.plane_count} planes
              </option>
            ))}
          </select>
        </label>
        {selectedMethod?.requires_checkpoint && (
          <p className="help">
            Volume reconstruction needs a matching checkpoint. Use DAPI-seeded z-link to preview
            proposal masks on these LIF stacks now.
          </p>
        )}
        <label>
          Depth reviewer
          <input value={reviewer} onChange={(e) => setReviewer(e.target.value)} placeholder="Name" />
        </label>
        <label>
          Depth evidence
          <input
            value={evidence}
            onChange={(e) => setEvidence(e.target.value)}
            placeholder="Why this stack is optical 3D"
          />
        </label>
        <label className="instance-check">
          <input type="checkbox" checked={allowReal} onChange={(e) => setAllowReal(e.target.checked)} />
          Approve a real-tissue proposal run on this converted LIF stack
        </label>
        <button
          className="primary"
          type="button"
          disabled={busy || !selected || Boolean(selectedMethod?.requires_checkpoint)}
          onClick={() => void startRun()}
        >
          {busy || run?.status.status === "running" ? "Running proposals…" : "Run instance workflow"}
        </button>
        <p className="help">
          Status: {run?.status.status || "idle"}
          {run?.status.cells != null ? ` · ${run.status.cells} proposal cells` : ""}
          {run?.status.dataset_type ? ` · ${run.status.dataset_type}` : ""}
        </p>
        {run?.status.error && <p role="alert">{run.status.error}</p>}
      </section>

      {selected && (
        <section className="instance-preview">
          <div className="instance-compare">
            <figure>
              <figcaption>Converted LIF plane</figcaption>
              {plainUrl ? (
                <img src={plainUrl} alt={`${selected.name} converted plane ${plane + 1}`} />
              ) : (
                <p>Loading converted plane…</p>
              )}
            </figure>
            <figure>
              <figcaption>Proposal instance overlay</figcaption>
              {overlayUrl ? (
                <img src={overlayUrl} alt={`${selected.name} proposal overlay ${plane + 1}`} />
              ) : (
                <p>Loading overlay…</p>
              )}
            </figure>
            <label>
              Plane {plane + 1} / {selected.plane_count}
              <input
                type="range"
                min={0}
                max={Math.max(0, selected.plane_count - 1)}
                value={plane}
                onChange={(e) => setPlane(Number(e.target.value))}
              />
            </label>
          </div>
          <div className="card">
            <h2>Proposal cells</h2>
            <p className="help">{run?.note || "No accepted labels are written by this workflow."}</p>
            {!run?.cells.length ? (
              <p>No proposal cells yet. Run the workflow to fill this table.</p>
            ) : (
              <table className="instance-table">
                <thead>
                  <tr>
                    <th>Cell</th>
                    <th>Voxels</th>
                    <th>Length µm</th>
                    <th>Branches</th>
                    <th>Status</th>
                  </tr>
                </thead>
                <tbody>
                  {run.cells.map((cell) => (
                    <tr key={cell.cell_id}>
                      <td>{cell.cell_id}</td>
                      <td>{cell.mask_voxels}</td>
                      <td>{cell.process_length_um || "—"}</td>
                      <td>{cell.branch_points || "—"}</td>
                      <td>{cell.measurement_status || "unreviewed"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </section>
      )}
    </main>
  );
}
