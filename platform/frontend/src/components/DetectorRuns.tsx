import { useEffect, useState } from "react";
import { api } from "../lib/api";
import { PROPOSAL_COLOR } from "../lib/boxSources";

export type Overlay = { id: string; xyxy: number[]; color: string; score: number; run: string; proposal: number; reviewed: boolean; owner: string | null };
export type PlaneRun = { id: string; name: string; scope: string; status: string; completed: number; total: number; created_at: string | null; error?: string };
type TileCounts = { pending: number; committed: number; discarded: number };

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

/**
 * Model boxes on one tile: show one saved run's proposals that are not committed yet, and
 * commit them, delete them, or undo this tile's commit. Runs are started from the stack page.
 */
export function DetectorRuns({ stack, tile, version, complete, runs, onOverlay, onTile, onError }: {
  stack: string; tile: string; version: number; complete: boolean; runs: PlaneRun[];
  onOverlay: (v: Overlay[]) => void; onTile: (tile: any) => void; onError: (s: string) => void;
}) {
  const [run, setRun] = useState("");
  const [threshold, setThreshold] = useState(0.4);
  const [counts, setCounts] = useState<TileCounts | null>(null);
  const [refresh, setRefresh] = useState(0);
  const [working, setWorking] = useState(false);
  const [outcome, setOutcome] = useState("");
  const finished = runs.filter((r) => r.status === "completed");
  const chosen = finished.find((r) => r.id === run);
  const finishedKey = finished.map((r) => `${r.id}:${r.created_at || ""}`).join("|");

  useEffect(() => {
    if (run && !chosen) setRun("");
  }, [run, chosen]);

  // Reopening a tile should show the latest completed model run, not hide overlays by default.
  useEffect(() => {
    if (run || !finished.length) return;
    const latest = [...finished].sort((a, b) =>
      String(b.created_at || "").localeCompare(String(a.created_at || "")),
    )[0];
    if (latest) setRun(latest.id);
  }, [tile, run, finishedKey]);

  useEffect(() => {
    let active = true;
    onOverlay([]);
    if (!chosen) return;
    api(`/api/detection-tiles/${tile}/detector-runs/${chosen.id}?threshold=${threshold}`)
      .then((rows: any[]) => {
        if (!active) return;
        onOverlay(rows.filter((r) => !r.reviewed).map((r) => ({
          id: `${chosen.id}/${r.id}`, run: chosen.id, proposal: r.id, xyxy: r.xyxy, reviewed: false,
          owner: r.owner, score: r.score, color: PROPOSAL_COLOR,
        })));
      })
      .catch((e) => active && onError(e.message));
    return () => {
      active = false;
    };
  }, [chosen?.id, threshold, tile, version, refresh]);

  useEffect(() => {
    let active = true;
    setCounts(null);
    if (!chosen) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    api(`/api/stacks/${stack}/detector-runs/${chosen.id}/summary?threshold=${threshold}&tile=${tile}`)
      .then((s) => {
        if (!active) return;
        setCounts(s.preparing ? null : s.tiles[tile] ?? null);
        if (s.preparing) timer = setTimeout(() => active && setRefresh((n) => n + 1), 4000);
      })
      .catch((e) => active && onError(e.message));
    return () => {
      active = false;
      if (timer) clearTimeout(timer);
    };
  }, [stack, chosen?.id, threshold, tile, version, refresh]);

  async function act(action: "commit" | "discard" | "undo-commit") {
    if (!chosen) return;
    setWorking(true);
    setOutcome("");
    try {
      const out = await api(`/api/detection-tiles/${tile}/detector-runs/${chosen.id}/${action}`, {
        method: "POST",
        body: JSON.stringify({ threshold, version }),
      });
      setOutcome(
        action === "commit"
          ? `${plural(out.committed, "box", "boxes")} committed` + (out.duplicates ? ` · ${plural(out.duplicates, "duplicate", "duplicates")} skipped` : "")
          : action === "discard"
            ? `${plural(out.discarded, "proposal", "proposals")} deleted`
            : `${plural(out.removed, "box", "boxes")} removed`,
      );
      if (out.tile) onTile(out.tile);
      setRefresh((n) => n + 1);
    } catch (e: any) {
      onError(e.message);
    } finally {
      setWorking(false);
    }
  }

  if (!finished.length) return null;
  return (
    <div className="card detector-results" data-testid="tile-model-results">
      <div className="detector-controls">
        <label>
          Model boxes{" "}
          <select value={run} onChange={(e) => setRun(e.target.value)} aria-label="Detector run">
            <option value="">Hidden</option>
            {finished.map((r) => (
              <option key={r.id} value={r.id}>
                {r.name} · {r.scope === "plane" ? "whole plane" : "tile"} · {r.created_at?.slice(0, 10) ?? r.id.slice(0, 8)}
              </option>
            ))}
          </select>
        </label>
        {chosen && (
          <label>
            Minimum confidence{" "}
            <input type="number" step=".05" min=".05" max="1" value={threshold}
              onChange={(e) => setThreshold(Math.min(1, Math.max(0.05, Number(e.target.value) || 0.4)))} />
          </label>
        )}
      </div>
      {chosen && !counts && <p className="help">Preparing this run's results…</p>}
      {chosen && counts && (
        <>
          <p className="counts">
            On this tile: {counts.pending} not committed yet (orange) · {counts.committed} committed · {counts.discarded} deleted
          </p>
          <div className="detector-controls">
            <button disabled={complete || working || !counts.pending} onClick={() => act("commit")}>
              Commit {plural(counts.pending, "box", "boxes")}
            </button>
            <button disabled={complete || working || !counts.pending} onClick={() => act("discard")}>
              Delete {plural(counts.pending, "proposal", "proposals")}
            </button>
            <button disabled={complete || working || !counts.committed} onClick={() => act("undo-commit")}>
              Undo commit on this tile
            </button>
          </div>
          {complete && <p className="help">This tile is complete. Reopen it to commit or delete model boxes.</p>}
        </>
      )}
      {outcome && <output>{outcome}</output>}
    </div>
  );
}
