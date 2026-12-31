import { Link } from "react-router-dom";

export default function HelpPage() {
  return (
    <main className="flow-page">
      <h1>PixCell workflow</h1>
      <ol>
        <li>
          Register a project pointing at a folder of SVS files in z-order. Choose the Model 1 tile
          size and overlap when you create the project (change later only from the project page).
        </li>
        <li>
          <strong>Annotate boxes (Model 1)</strong> on a stack: open tiles from the project grid.
          Draw whole-cell and fragment boxes, or review frozen stain proposals, then mark the tile
          complete. Completing a tile exports Model-2 folders for every reviewed object (1 plane, or
          3 when neighbors exist).
        </li>
        <li>
          <strong>Annotate morphology (Model 2)</strong>: open an exported or imported cell folder,
          draw the mask on one or more planes, grade Quality 0-5, mark complete. Whole-cell
          morphology and fragment coverage stay separate. Single-plane folders are valid.
        </li>
        <li>
          <strong>Train</strong>: pick complete tiles to train the detector, or complete cell folders
          to train the morphology model. The two trainings are independent.
        </li>
        <li>
          Review saved detector models on <Link to="/models">Models</Link>, including later Save
          history. Use Jobs on the project page to follow cluster training and related jobs.
        </li>
      </ol>
      <p className="muted">
        Hand annotation on a tile or cell crop is unchanged: pan and zoom the image, draw boxes or
        masks, then mark the item complete. Viewer tools and settings sit in the left panel so the
        image can use the full window height.
      </p>
      <Link to="/">← Projects</Link>
    </main>
  );
}
