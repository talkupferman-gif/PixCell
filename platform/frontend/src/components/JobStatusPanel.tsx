import type { ReactNode } from "react";

export type ClusterInfo = {
  job_num?: string | null;
  partition?: string | null;
  name?: string | null;
  user?: string | null;
  state?: string | null;
  time?: string | null;
  time_limit?: string | null;
  nodes?: string | null;
  node?: string | null;
};

export type JobProgressDetail = {
  fraction?: number | null;
  phase?: string | null;
  epoch?: number | null;
  epochs?: number | null;
  windows_done?: number | null;
  windows_total?: number | null;
  last_loss?: number | null;
};

export type JobMonitor = {
  id: string;
  status: string;
  error?: string | null;
  cluster?: ClusterInfo | null;
  progress?: number | null;
  progress_detail?: JobProgressDetail | null;
  log_lines?: string[] | null;
  created_at?: string | null;
  finished_at?: string | null;
  phase?: string | null;
  windows_done?: number | null;
  windows_total?: number | null;
};

const CLUSTER_COLUMNS: { key: keyof ClusterInfo; title: string }[] = [
  { key: "job_num", title: "Job ID" },
  { key: "partition", title: "Partition" },
  { key: "name", title: "Name" },
  { key: "user", title: "User" },
  { key: "state", title: "State" },
  { key: "time", title: "Time" },
  { key: "nodes", title: "Nodes" },
  { key: "node", title: "Node" },
];

function cell(value: string | null | undefined): string {
  return value && String(value).trim() ? String(value) : "—";
}

function fractionOf(job: JobMonitor): number | null {
  const detail = job.progress_detail?.fraction;
  if (detail != null && Number.isFinite(detail)) return Math.max(0, Math.min(1, detail));
  if (job.progress != null && Number.isFinite(job.progress)) return Math.max(0, Math.min(1, job.progress));
  return null;
}

export function JobStatusPanel({
  job,
  title = "Job status",
  extra,
}: {
  job: JobMonitor;
  title?: string;
  extra?: ReactNode;
}) {
  const cluster = job.cluster || {};
  const detail = job.progress_detail || {};
  const fraction = fractionOf(job);
  const pct = fraction != null ? Math.round(fraction * 100) : null;
  const phase = detail.phase || job.phase || job.status;
  const windowsDone = detail.windows_done ?? job.windows_done;
  const windowsTotal = detail.windows_total ?? job.windows_total;
  const logs = job.log_lines || [];

  return (
    <section className="job-status-panel" aria-label={title}>
      <div className="job-status-heading">
        <strong>{title}</strong>
        <span className="muted">
          {job.status}
          {phase && phase !== job.status ? ` · ${phase}` : ""}
        </span>
      </div>

      <div className="job-cluster-wrap">
        <div className="job-cluster-title">Cluster job</div>
        <dl className="job-cluster-grid">
          {CLUSTER_COLUMNS.map((col) => (
            <div key={col.key} className="job-cluster-item">
              <dt>{col.title}</dt>
              <dd>{cell(cluster[col.key])}</dd>
            </div>
          ))}
        </dl>
        {cluster.time_limit ? (
          <p className="muted job-cluster-limit">Time limit: {cluster.time_limit}</p>
        ) : null}
      </div>

      <div className="job-progress-block">
        <div className="job-progress-meta">
          <span>
            {pct != null ? `${pct}%` : "Progress unavailable"}
            {detail.epoch != null && detail.epochs != null ? ` · epoch ${detail.epoch}/${detail.epochs}` : ""}
            {windowsTotal ? ` · windows ${windowsDone ?? 0}/${windowsTotal}` : ""}
            {detail.last_loss != null ? ` · last loss ${detail.last_loss.toFixed(4)}` : ""}
          </span>
        </div>
        <div className="job-progress-bar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct ?? 0} role="progressbar">
          <span style={{ width: `${pct ?? 0}%` }} />
        </div>
      </div>

      {logs.length > 0 && (
        <div className="job-log-block">
          <div className="job-cluster-title">Log</div>
          <pre className="job-log-lines">{logs.join("\n")}</pre>
        </div>
      )}
      {job.error ? <p className="status-pill bad">{job.error}</p> : null}
      {extra}
    </section>
  );
}
