import { useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api } from "../lib/api";

type StackSummary = {
  id: string;
  name: string;
  plane_count: number;
  pixel_size_x_um?: number;
  pixel_size_y_um?: number;
};
type ProjectView = {
  id: string;
  name: string;
  workflow?: string;
  stacks: StackSummary[];
  can_manage_stacks?: boolean;
  can_delete_project?: boolean;
};
type StackDetail = {
  id: string;
  name: string;
  pixel_size_x_um: number;
  pixel_size_y_um: number;
  planes: { id: string; z_um: number | null; width: number; height: number; missing: boolean }[];
};
type MethodCard = {
  id: string;
  summary: string;
  requires_checkpoint: boolean;
  output: string;
};
type RunState = {
  status: { status: string; error?: string; cells?: number; dataset_type?: string; method?: string };
  cells: { cell_id: string }[];
  note?: string;
};

export default function InstanceWorkflowPage() {
  const { projectId } = useParams();
  const [project, setProject] = useState<ProjectView | null>(null);
  const [methods, setMethods] = useState<MethodCard[]>([]);
  const [stackId, setStackId] = useState("");
  const [stack, setStack] = useState<StackDetail | null>(null);
  const [method, setMethod] = useState("dapi_seeded_zlink");
  const [allowReal, setAllowReal] = useState(false);
  const [reviewer, setReviewer] = useState("");
  const [evidence, setEvidence] = useState("");
  const [run, setRun] = useState<RunState | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const stacks = project?.stacks || [];
  const selected = useMemo(
    () => stacks.find((item) => item.id === stackId) || stacks[0],
    [stacks, stackId],
  );
  const selectedMethod = methods.find((item) => item.id === method);
  const presentPlanes = stack?.planes.filter((plane) => !plane.missing) || [];
  const zValues = presentPlanes.map((plane) => plane.z_um).filter((value): value is number => value != null);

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
    if (!selected) {
      setStack(null);
      setRun(null);
      return;
    }
    setStack(null);
    setRun(null);
    refreshRun(selected.id).catch((err: Error) => setError(err.message));
    api<StackDetail>(`/api/stacks/${selected.id}`)
      .then(setStack)
      .catch((err: Error) => setError(err.message));
  }, [selected?.id]);

  useEffect(() => {
    if (run?.status.status !== "running" || !selected) return;
    const timer = window.setInterval(() => {
      refreshRun(selected.id).catch((err: Error) => setError(err.message));
    }, 1500);
    return () => window.clearInterval(timer);
  }, [run?.status.status, selected?.id]);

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
      <Link to="/">← Projects</Link>
      <h1>{project.name}</h1>
      <p className="help">
        Choose a converted stack, run a proposal model, then open the stack to inspect planes and
        draw training masks. Not every nucleus is a marked cell. Proposal masks are not accepted labels.
      </p>
      {error && <div role="alert">{error}</div>}

      <section className="card instance-controls">
        <label>
          Stack
          <select value={selected?.id || ""} onChange={(e) => setStackId(e.target.value)}>
            {stacks.map((item) => (
              <option key={item.id} value={item.id}>
                {item.name} · {item.plane_count} planes
              </option>
            ))}
          </select>
        </label>
      </section>

      {selected && (
        <section className="card instance-meta">
          <h2>{selected.name}</h2>
          <p>
            {selected.plane_count} planes
            {stack ? ` · ${stack.pixel_size_x_um} × ${stack.pixel_size_y_um} µm/px` : ""}
            {presentPlanes[0] ? ` · ${presentPlanes[0].width} × ${presentPlanes[0].height} px` : ""}
            {zValues.length ? ` · z ${Math.min(...zValues)}–${Math.max(...zValues)} µm` : ""}
          </p>
          <p className="help">
            Run status: {run?.status.status || "idle"}
            {run?.status.cells != null ? ` · ${run.status.cells} proposal cells` : ""}
            {run?.status.method ? ` · ${run.status.method}` : ""}
          </p>
          {run?.status.error && <p role="alert">{run.status.error}</p>}
          <Link className="primary button-link" to={`/projects/${projectId}/stacks/${selected.id}`}>
            Open stack
          </Link>
        </section>
      )}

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
        {selectedMethod?.requires_checkpoint && (
          <p className="help">
            Volume reconstruction needs a matching checkpoint. Use DAPI-seeded z-link only as a
            proposal baseline.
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
          {busy || run?.status.status === "running" ? "Running proposals…" : "Run selected model"}
        </button>
      </section>
    </main>
  );
}
