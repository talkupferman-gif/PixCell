/** Where a saved box came from, and the colour it is drawn in. */

export const HAND = "Hand-drawn";
export const HAND_COLOR = "#0066ff";
/** Model proposals that are not committed yet. */
export const PROPOSAL_COLOR = "#ff922b";
// No blues or oranges: those mean hand-drawn and not-yet-committed.
const PALETTE = ["#2f9e44", "#ae3ec9", "#e64980", "#0c8599", "#74b816", "#7048e8", "#a0522d", "#c92a2a"];

export type Sourced = { source_run?: string | null; source_model?: string | null };

export function sourceLabel(box: Sourced, runNames: Record<string, string>): string {
  if (!box.source_run) return HAND;
  return box.source_model || runNames[box.source_run] || "Model (run deleted)";
}

/** One colour per model name; the same names always get the same colours. */
export function sourceColors(labels: Iterable<string>): Record<string, string> {
  const models = [...new Set(labels)].filter((l) => l !== HAND).sort();
  return Object.fromEntries([[HAND, HAND_COLOR], ...models.map((l, i) => [l, PALETTE[i % PALETTE.length]])]);
}
