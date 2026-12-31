export type ValidationScores = {
  ground_truth?: number | null;
  precision?: number | null;
  recall?: number | null;
  ap50?: number | null;
  matched_iou?: number | null;
  confidence?: number | null;
  score_floor?: number | null;
};

export type TrainHistoryRow = {
  epoch?: number;
  windows?: number;
  loss?: number;
};

export type TrainMetrics = {
  validation?: ValidationScores | null;
  parent_validation?: ValidationScores | null;
  history?: TrainHistoryRow[] | null;
  dataset_type?: string;
  dataset_id?: string;
} & Record<string, unknown>;

export type TrainSummary = {
  architecture?: string;
  metrics?: TrainMetrics | null;
  hyperparameters?: Record<string, unknown> | null;
  name_hint?: string;
  train_label?: string;
  parent_name?: string | null;
  parent_id?: string | null;
};

type ScoreRow = {
  key: keyof ValidationScores;
  label: string;
  kind: "count" | "score";
};

const SCORE_ROWS: ScoreRow[] = [
  { key: "ground_truth", label: "Ground truth boxes", kind: "count" },
  { key: "precision", label: "Precision", kind: "score" },
  { key: "recall", label: "Recall", kind: "score" },
  { key: "ap50", label: "AP50", kind: "score" },
  { key: "matched_iou", label: "Matched IoU", kind: "score" },
];

function asNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function asScores(value: unknown): ValidationScores | null {
  if (!value || typeof value !== "object") return null;
  return value as ValidationScores;
}

export function formatScore(value: number | null | undefined, kind: "count" | "score" = "score"): string {
  const n = asNumber(value);
  if (n == null) return "—";
  if (kind === "count") return String(Math.round(n));
  return n.toFixed(3);
}

function formatDelta(parent: number | null, child: number | null, kind: "count" | "score"): string {
  if (parent == null || child == null) return "—";
  const delta = child - parent;
  const sign = delta > 0 ? "+" : "";
  if (kind === "count") return `${sign}${Math.round(delta)}`;
  return `${sign}${delta.toFixed(3)}`;
}

export function childValidation(metrics: unknown): ValidationScores | null {
  if (!metrics || typeof metrics !== "object") return null;
  const row = metrics as Record<string, unknown>;
  const nested = row.metrics && typeof row.metrics === "object" ? (row.metrics as Record<string, unknown>) : row;
  return asScores(nested.validation) || asScores(row.validation);
}

export function parentValidation(metrics: unknown): ValidationScores | null {
  if (!metrics || typeof metrics !== "object") return null;
  const row = metrics as Record<string, unknown>;
  const nested = row.metrics && typeof row.metrics === "object" ? (row.metrics as Record<string, unknown>) : row;
  return asScores(nested.parent_validation) || asScores(row.parent_validation);
}

export function datasetTypeOf(metrics: unknown): string {
  if (!metrics || typeof metrics !== "object") return "unlabeled";
  const row = metrics as Record<string, unknown>;
  if (typeof row.dataset_type === "string" && row.dataset_type) return row.dataset_type;
  const nested = row.metrics && typeof row.metrics === "object" ? (row.metrics as Record<string, unknown>) : null;
  if (nested && typeof nested.dataset_type === "string" && nested.dataset_type) return nested.dataset_type;
  return "unlabeled";
}

function hyperparameterEntries(hp: Record<string, unknown> | null | undefined): [string, string][] {
  if (!hp) return [];
  return Object.entries(hp).map(([key, value]) => [key, value == null ? "—" : String(value)]);
}

function nestedMetrics(metrics: unknown): Record<string, unknown> {
  if (!metrics || typeof metrics !== "object") return {};
  const row = metrics as Record<string, unknown>;
  return row.metrics && typeof row.metrics === "object" ? (row.metrics as Record<string, unknown>) : row;
}

export function maskScores(metrics: unknown): { iou: number | null; dice: number | null } | null {
  const nested = nestedMetrics(metrics);
  const iou = asNumber(nested.iou);
  const dice = asNumber(nested.dice);
  if (iou == null && dice == null) return null;
  return { iou, dice };
}

export function TrainComparison({
  summary,
  parentName,
  fullRecord,
}: {
  summary: TrainSummary;
  parentName?: string | null;
  fullRecord?: unknown;
}) {
  const metrics = summary.metrics || {};
  const parent = parentValidation(metrics);
  const child = childValidation(metrics);
  const masks = maskScores(metrics);
  const history = Array.isArray(metrics.history) ? metrics.history : [];
  const datasetType = datasetTypeOf(metrics);
  const parentLabel = parentName || summary.parent_name || "Starting model";
  const childLabel = summary.name_hint || "New run";

  return (
    <div className="train-comparison">
      <h4>Training comparison</h4>
      <p className="muted">
        {parentLabel} vs {childLabel}
        {summary.architecture ? ` · ${summary.architecture}` : ""}
        {summary.train_label ? ` · ${summary.train_label}` : ""}
      </p>
      <p className="muted">
        Dataset label: {datasetType}. Scores are software measurements, not a biology claim.
      </p>

      {!child && !masks && <p className="muted">Child validation scores were not recorded for this run.</p>}
      {!parent && !masks && <p className="muted">Parent baseline was unavailable, so only the new-run scores are shown.</p>}

      {masks && (
        <div className="train-compare-wrap">
          <table className="train-compare-table">
            <thead>
              <tr>
                <th>Metric</th>
                <th>{childLabel}</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <th scope="row">IoU</th>
                <td>{formatScore(masks.iou)}</td>
              </tr>
              <tr>
                <th scope="row">Dice</th>
                <td>{formatScore(masks.dice)}</td>
              </tr>
            </tbody>
          </table>
        </div>
      )}

      {!masks && (
        <div className="train-compare-wrap">
          <table className="train-compare-table">
            <thead>
              <tr>
                <th>Metric</th>
                <th>{parentLabel}</th>
                <th>{childLabel}</th>
                <th>Change</th>
              </tr>
            </thead>
            <tbody>
              {SCORE_ROWS.map((row) => {
                const parentValue = parent ? asNumber(parent[row.key]) : null;
                const childValue = child ? asNumber(child[row.key]) : null;
                return (
                  <tr key={row.key}>
                    <th scope="row">{row.label}</th>
                    <td>{formatScore(parentValue, row.kind)}</td>
                    <td>{formatScore(childValue, row.kind)}</td>
                    <td>{formatDelta(parentValue, childValue, row.kind)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {history.length > 0 && (
        <div>
          <h5>Epoch history</h5>
          <div className="train-compare-wrap">
            <table className="train-compare-table">
              <thead>
                <tr>
                  <th>Epoch</th>
                  <th>Windows</th>
                  <th>Loss</th>
                </tr>
              </thead>
              <tbody>
                {history.map((row, index) => (
                  <tr key={`${row.epoch ?? index}`}>
                    <td>{row.epoch ?? index + 1}</td>
                    <td>{row.windows ?? "—"}</td>
                    <td>{formatScore(asNumber(row.loss))}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {hyperparameterEntries(summary.hyperparameters).length > 0 && (
        <div>
          <h5>Hyperparameters</h5>
          <dl className="train-hp-list">
            {hyperparameterEntries(summary.hyperparameters).map(([key, value]) => (
              <div key={key} className="train-hp-item">
                <dt>{key}</dt>
                <dd>{value}</dd>
              </div>
            ))}
          </dl>
        </div>
      )}

      <details>
        <summary>Full record</summary>
        <pre className="train-full-record">{JSON.stringify(fullRecord ?? summary, null, 2)}</pre>
      </details>
    </div>
  );
}

export function ScoreSummary({ metrics }: { metrics: unknown }) {
  const masks = maskScores(metrics);
  if (masks) {
    return (
      <span className="muted">
        IoU {formatScore(masks.iou)} · Dice {formatScore(masks.dice)}
      </span>
    );
  }
  const child = childValidation(metrics);
  if (!child) return <span className="muted">No validation scores yet</span>;
  return (
    <span className="muted">
      precision {formatScore(child.precision)} · recall {formatScore(child.recall)} · AP50 {formatScore(child.ap50)}
    </span>
  );
}
