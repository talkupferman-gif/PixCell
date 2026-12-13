/** Where a saved box came from, and the colour it is drawn in (Part-1 UX). */

export const HAND = "Hand-drawn";
/** All committed boxes (hand-drawn or previously committed from a model). */
export const HAND_COLOR = "#0066ff";
/** Model proposals that are not committed yet. */
export const PROPOSAL_COLOR = "#ff922b";
/** Alternate proposal palette when multiple runs are distinguished in overlays. */
export const PROPOSAL_PALETTE = ["#ff922b", "#e03131", "#9c36b5"];

export type Sourced = { source_run?: string | null; source_model?: string | null };

export function sourceLabel(box: Sourced, runNames: Record<string, string>): string {
  if (!box.source_run) return HAND;
  return box.source_model || runNames[box.source_run] || "Model (run deleted)";
}

/**
 * Part-1 colour rule: every committed box is blue.
 * Model provenance is shown in the legend text, not via per-model colours.
 */
export function sourceColors(labels: Iterable<string>): Record<string, string> {
  const models = [...new Set(labels)].filter((l) => l !== HAND);
  return Object.fromEntries([
    [HAND, HAND_COLOR],
    ...models.map((l) => [l, HAND_COLOR] as const),
  ]);
}

export function proposalColor(index = 0): string {
  return PROPOSAL_PALETTE[index % PROPOSAL_PALETTE.length];
}
