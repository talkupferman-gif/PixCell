import { Link } from "react-router-dom";

export default function HelpPage() {
  return (
    <div style={{ padding: "1rem", maxWidth: 720, display: "grid", gap: "1rem" }}>
      <h2>Simple two-model workflow</h2>
      <ol>
        <li>
          Register a project pointing at a folder of SVS files in z-order. Choose the Model 1 tile
          size and overlap when you create the project (change later only from the project page).
        </li>
        <li>
          <strong>Annotate boxes (Model 1)</strong> on a stack: open tiles from the project grid.
          Draw cell boxes, then mark the tile complete. Completing a tile exports Model-2 cell
          folders automatically (1 plane, or 3 when neighbors exist).
        </li>
        <li>
          <strong>Annotate morphology (Model 2)</strong>: open an exported or imported cell folder,
          draw the mask on one or more planes, mark complete. Single-plane folders are valid.
        </li>
        <li>
          <strong>Train</strong>: pick complete tiles to train the detector, or complete cell folders
          to train the morphology model. The two trainings are independent.
        </li>
      </ol>
      <p className="muted">
        Classic workspace and legacy two-stage pages remain linked from the project page for rollback.
      </p>
      <Link to="/">← Projects</Link>
    </div>
  );
}
