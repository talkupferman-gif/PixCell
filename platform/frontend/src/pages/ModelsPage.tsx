import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";

type Model = {
  id: string;
  name: string;
  architecture: string;
  label?: string;
  seed?: boolean;
  metrics?: any;
};

export default function ModelsPage() {
  const [part1, setPart1] = useState<Model[]>([]);
  const [part2Message, setPart2Message] = useState("");
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");

  async function refresh() {
    const a = await api<{ models: Model[] }>("/api/models?stage=part1");
    setPart1(a.models || []);
    const b = await api<{ message?: string }>("/api/models?stage=part2");
    setPart2Message(b.message || "Part 2 models are not available yet.");
  }

  useEffect(() => {
    refresh().catch((e) => setError(String(e.message || e)));
  }, []);

  async function remove(model: Model) {
    const seedNote = model.seed
      ? " This is a seed/base model — it will be hidden from the app (shared runtime weights are kept on disk)."
      : " This removes its published weights and all runs/masks from every project.";
    if (!confirm(`Delete model “${model.name}” everywhere?${seedNote}`)) {
      return;
    }
    try {
      setError("");
      await api(`/api/models/part1/${model.id}?remove_boxes=true`, { method: "DELETE" });
      setStatus(`Deleted ${model.name}`);
      await refresh();
    } catch (e: any) {
      setError(e.message || String(e));
    }
  }

  return (
    <main className="flow-page">
      <Link to="/">← Projects</Link>
      <h1>Models</h1>
      <p className="muted">App-level registry. Part 1 = cell bounding boxes. Part 2 comes later.</p>
      {error && <div className="status-pill bad">{error}</div>}
      {status && <div className="status-pill">{status}</div>}

      <section className="card" style={{ marginTop: "1rem" }}>
        <h2>Part 1</h2>
        {!part1.length ? (
          <p className="muted">No Part 1 models registered yet. Configure detector seeds on the cluster.</p>
        ) : (
          <ul style={{ listStyle: "none", padding: 0, display: "grid", gap: "0.75rem" }}>
            {part1.map((m) => (
              <li key={m.id} style={{ display: "flex", gap: "1rem", alignItems: "center", flexWrap: "wrap" }}>
                <strong>{m.name}</strong>
                <span className="muted">{m.label || m.architecture}</span>
                {m.seed && <span className="muted">seed</span>}
                {m.metrics?.metrics && (
                  <span className="muted" title={JSON.stringify(m.metrics)}>
                    metrics available
                  </span>
                )}
                <button type="button" onClick={() => void remove(m)}>
                  Delete
                </button>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="card" style={{ marginTop: "1rem" }}>
        <h2>Part 2</h2>
        <p className="muted">{part2Message}</p>
      </section>
    </main>
  );
}
