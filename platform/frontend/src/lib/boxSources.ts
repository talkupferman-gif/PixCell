/** Where a saved box came from, and the colour it is drawn in (Part-1 UX). */

/** Saved boxes: hand-drawn, edited, or committed from a model — one legend label. */
export const COMMITTED = "Committed";
/** @deprecated Use COMMITTED — kept as alias for older imports. */
export const HAND = COMMITTED;
/** All committed boxes share one colour. */
export const HAND_COLOR = "#0066ff";
/** Model proposals that are not committed yet. */
export const PROPOSAL_COLOR = "#ff922b";
/** Alternate proposal palette when multiple runs are distinguished in overlays. */
export const PROPOSAL_PALETTE = ["#ff922b", "#e03131", "#9c36b5"];

export type Sourced = { source_run?: string | null; source_model?: string | null };

/**
 * Every box already on the tile is a committed annotation.
 * Model provenance stays in the DB for undo/delete-run; the legend does not split it out.
 */
export function sourceLabel(_box: Sourced, _runNames: Record<string, string> = {}): string {
  return COMMITTED;
}

/**
 * Part-1 colour rule: every committed box is blue.
 * Pending proposals use PROPOSAL_COLOR via the overlay path, not this map.
 */
export function sourceColors(labels: Iterable<string>): Record<string, string> {
  const unique = [...new Set(labels)];
  return Object.fromEntries(unique.map((l) => [l, HAND_COLOR] as const));
}

export function proposalColor(index = 0): string {
  return PROPOSAL_PALETTE[index % PROPOSAL_PALETTE.length];
}
