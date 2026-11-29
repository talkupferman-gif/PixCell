"""Whole-cell quality grades for volume training (annotation-platform contract).

Grade meanings and intended training behavior:

| Grade | Meaning | Training |
| --- | --- | --- |
| 5 | Trusted complete mask | Full mask/shape/connectivity; weight 1.0 |
| 4 | Usable outline | Full shape supervision; weight 0.5 |
| 3 | Presence only | Objectness/presence; no trusted shape/topology |
| 2 | Ignore | Excluded from learning (handled in crop) |
| 1 | Rejected proposal | Negative: discourage repeating this detection |
| 0 | Ungraded | Not trusted; treated like ignore for positives |

Legacy annotations without a grade attr default to grade 5 in Annotations.crop
for backward compatibility with existing volume datasets.
"""

from __future__ import annotations

GRADE_MEANINGS = {
    5: "trusted_complete",
    4: "usable_outline",
    3: "presence_only",
    2: "ignore",
    1: "rejected_negative",
    0: "ungraded",
}

SHAPE_GRADES = {4, 5}
PRESENCE_GRADES = {3, 4, 5}
NEGATIVE_GRADES = {1}
WEIGHT = {5: 1.0, 4: 0.5, 3: 0.5, 1: 1.0}
