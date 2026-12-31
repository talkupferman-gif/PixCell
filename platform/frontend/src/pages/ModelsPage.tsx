import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { ScoreSummary, TrainComparison, type TrainSummary, childValidation, datasetTypeOf } from "../components/TrainComparison";
import { api } from "../lib/api";

type Model = {
  id: string;
  name: string;
  architecture: string;
  label?: string;
  seed?: boolean;
  parent?: string | null;
  metrics?: unknown;
};

type HistoryEntry = {
  file?: string;
  saved_at_utc?: string;
  train_label?: string;
  dataset_type?: string;
  parent_model_id?: string | null;
  hyperparameters?: Record<string, unknown>;
  metrics?: unknown;
};

type HistoryPayload = {
  id: string;
  name: string;
  parent?: string | null;
  latest?: unknown;
  history: HistoryEntry[];
};

function summaryFromHistory(entry: HistoryEntry, architecture: string, name: string): TrainSummary {
  let metrics: TrainSummary["metrics"] = null;
  if (entry.metrics && typeof entry.metrics === "object") {
    const wrapper = entry.metrics as { dataset_type?: string; metrics?: TrainSummary["metrics"] } & TrainSummary["metrics"];
    const nested = wrapper.metrics && typeof wrapper.metrics === "object" ? wrapper.metrics : wrapper;
    metrics = {
      ...nested,
      dataset_type: entry.dataset_type || wrapper.dataset_type || nested.dataset_type,
    };
  }
  return {
    architecture,
    name_hint: name,
    train_label: entry.train_label,
    parent_id: entry.parent_model_id,
    hyperparameters: entry.hyperparameters || null,
    metrics,
  };
}

export default function ModelsPage() {
  const [part1, setPart1] = useState<Model[]>([]);
  const [part2, setPart2] = useState<Model[]>([]);
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");
  const [openId, setOpenId] = useState("");
  const [history, setHistory] = useState<HistoryPayload | null>(null);
  const [historyError, setHistoryError] = useState("");

  async function refresh() {
    const a = await api<{ models: Model[] }>("/api/models?stage=part1");
    setPart1(a.models || []);
    const b = await api<{ models: Model[] }>("/api/models?stage=part2");
    setPart2(b.models || []);
  }

  useEffect(() => {
    refresh().catch((e) => setError(String(e.message || e)));
  }, []);

  async function toggleHistory(model: Model) {
    if (openId === model.id) {
      setOpenId("");
      setHistory(null);
      setHistoryError("");
      return;
    }
    setOpenId(model.id);
    setHistory(null);
    setHistoryError("");
    try {
      const payload = await api<HistoryPayload>(`/api/models/part1/${model.id}/history`);
      setHistory(payload);
    } catch (e) {
      setHistoryError(e instanceof Error ? e.message : String(e));
    }
  }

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
      if (openId === model.id) {
        setOpenId("");
        setHistory(null);
      }
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  return (
    <main className="flow-page">
      <Link to="/">← Projects</Link>
      <h1>Models</h1>
      <p className="muted">App-level registry. Part 1 = cell bounding boxes. Part 2 = Cellpose-SAM morphology masks.</p>
      {error && <div className="status-pill bad">{error}</div>}
      {status && <div className="status-pill">{status}</div>}

      <section className="card">
        <h2>Part 1</h2>
        {!part1.length ? (
          <p className="muted">No Part 1 models registered yet. Configure detector seeds on the cluster.</p>
        ) : (
          <ul className="stack-list">
            {part1.map((m) => (
              <li key={m.id} className="model-history-item">
                <div className="model-row">
                  <strong>{m.name}</strong>
                  <span className="muted">{m.label || m.architecture}</span>
                  {m.seed && <span className="muted">seed</span>}
                  {!m.seed && <ScoreSummary metrics={m.metrics} />}
                  {!m.seed && childValidation(m.metrics) && (
                    <span className="muted">dataset {datasetTypeOf(m.metrics)}</span>
                  )}
                  <button type="button" onClick={() => void toggleHistory(m)}>
                    {openId === m.id ? "Hide history" : "History"}
                  </button>
                  <button type="button" onClick={() => void remove(m)}>
                    Delete
                  </button>
                </div>
                {openId === m.id && (
                  <div className="model-history-panel">
                    {historyError && <div className="status-pill bad">{historyError}</div>}
                    {!history && !historyError && <p className="muted">Loading history…</p>}
                    {history && history.history.length === 0 && (
                      <p className="muted">
                        {m.seed
                          ? "Seed models keep the original checkpoint. Fine-tune history starts after the first Save."
                          : "No Save history files yet. The latest metrics above are still stored with this model."}
                      </p>
                    )}
                    {history?.history
                      .slice()
                      .reverse()
                      .map((entry, index) => (
                        <details key={entry.file || `${entry.saved_at_utc}-${index}`} open={index === 0}>
                          <summary>
                            {entry.saved_at_utc || "Saved run"}
                            {entry.train_label ? ` · ${entry.train_label}` : ""}
                          </summary>
                          <TrainComparison
                            summary={summaryFromHistory(entry, m.architecture, m.name)}
                            parentName={entry.parent_model_id || m.parent || "Starting model"}
                            fullRecord={entry}
                          />
                        </details>
                      ))}
                  </div>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="card">
        <h2>Part 2</h2>
        {!part2.length ? (
          <p className="muted">No Part 2 models registered yet.</p>
        ) : (
          <ul className="stack-list">
            {part2.map((m) => (
              <li key={m.id} className="model-history-item">
                <div className="model-row">
                  <strong>{m.name}</strong>
                  <span className="muted">{m.label || m.architecture}</span>
                  {m.seed && <span className="muted">seed</span>}
                  {!m.seed && <ScoreSummary metrics={m.metrics} />}
                  <button
                    type="button"
                    onClick={() => {
                      void api(`/api/models/part2/${m.id}`, { method: "DELETE" })
                        .then(() => refresh())
                        .catch((e) => setError(String(e.message || e)));
                    }}
                  >
                    Delete
                  </button>
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>
    </main>
  );
}
