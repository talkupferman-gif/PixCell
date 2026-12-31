import { FormEvent, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import LifImportForm from "../components/LifImportForm";

type Project = {
  id: string;
  name: string;
  description: string;
  source_folder: string;
  stack_count: number;
  updated_at: string;
  workflow?: string;
};

export default function GalleryPage() {
  const [projects, setProjects] = useState<Project[]>([]);
  const [name, setName] = useState("");
  const [folder, setFolder] = useState("");
  const [browsePath, setBrowsePath] = useState("");
  const [entries, setEntries] = useState<any[]>([]);
  const [tileSize, setTileSize] = useState(4096);
  const [overlap, setOverlap] = useState(512);
  const [workflow, setWorkflow] = useState("two_model");
  const [error, setError] = useState("");

  async function refresh() {
    setProjects(await api("/api/projects"));
  }

  useEffect(() => {
    refresh().catch((e) => setError(String(e.message || e)));
  }, []);

  async function browse(path: string) {
    const res = await api<{ path: string; entries: any[]; svs_files: any[] }>("/api/files/browse", {
      method: "POST",
      body: JSON.stringify({ path }),
    });
    setBrowsePath(res.path);
    setEntries(res.entries);
    setFolder(res.path);
  }

  async function create(e: FormEvent) {
    e.preventDefault();
    await api("/api/projects", {
      method: "POST",
      body: JSON.stringify({
        name,
        source_folder: folder,
        description: "",
        detector_tile_size: tileSize,
        detector_overlap: overlap,
        workflow,
      }),
    });
    setName("");
    await refresh();
  }

  return (
    <main className="flow-page">
      <div className="page-header">
        <h1>Projects</h1>
        <Link to="/models" className="guest-hidden">
          Models
        </Link>
      </div>
      <p className="muted">
        One project = one cluster folder of SVS files, or converted stacks from a LIF file. Original images stay
        read-only on the cluster.
      </p>
      {error && <div className="status-pill bad">{error}</div>}
      <div className="gallery card">
        {projects.length === 0 ? (
          <p className="muted">No projects yet.</p>
        ) : (
          <table className="catalog-table">
            <thead>
              <tr>
                <th>Name</th>
                <th>Workflow</th>
                <th>Stacks</th>
                <th>Updated</th>
              </tr>
            </thead>
            <tbody>
              {projects.map((p) => (
                <tr key={p.id}>
                  <td>
                    <Link to={`/projects/${p.id}`}>{p.name}</Link>
                  </td>
                  <td>{p.workflow === "instance_masks" ? "instance masks" : "two-model"}</td>
                  <td>{p.stack_count}</td>
                  <td>{p.updated_at.replace("T", " ").slice(0, 16)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      <details className="project-tools guest-hidden"><summary>Add project</summary><form className="card create-form" onSubmit={create}>
        <h3>Register project from cluster folder</h3>
        <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Project name" required />
        <div className="browse-row">
          <input value={folder} onChange={(e) => setFolder(e.target.value)} placeholder="Permitted source folder" required />
          <button type="button" onClick={() => browse(folder || browsePath || ".")}>
            Browse
          </button>
        </div>
        <fieldset className="project-grid-settings">
          <legend>Project workflow</legend>
          <label>
            <input type="radio" name="workflow" checked={workflow === "two_model"} onChange={() => setWorkflow("two_model")} />
            Two-model boxes and morphology
          </label>
          <label>
            <input type="radio" name="workflow" checked={workflow === "instance_masks"} onChange={() => setWorkflow("instance_masks")} />
            Instance masks for converted stacks
          </label>
        </fieldset>
        <fieldset className="project-grid-settings">
          <legend>Model 1 tile grid</legend>
          <p className="help">
            Chosen once when you create the project. The boxes page uses this grid and does not offer
            resizing.
          </p>
          <div className="inline-fields">
            <label>
              Tile size (px)
              <input
                type="number"
                min={256}
                max={8192}
                step={256}
                value={tileSize}
                onChange={(e) => setTileSize(Number(e.target.value) || 4096)}
              />
            </label>
            <label>
              Overlap (px)
              <input
                type="number"
                min={0}
                max={tileSize - 1}
                step={64}
                value={overlap}
                onChange={(e) => setOverlap(Number(e.target.value) || 0)}
              />
            </label>
          </div>
        </fieldset>
        {browsePath && (
          <div className="help">
            Browsing <code>{browsePath}</code>
            <ul>
              {entries.map((e) => (
                <li key={e.path}>
                  {e.is_dir ? (
                    <button type="button" onClick={() => browse(e.path)}>
                      📁 {e.name}
                    </button>
                  ) : (
                    <span>
                      {e.name}
                      {e.is_svs ? " (SVS)" : ""}
                    </span>
                  )}
                </li>
              ))}
            </ul>
          </div>
        )}
        <button className="primary" type="submit">
          Create project
        </button>
      </form>
      <LifImportForm
        mode="create"
        tileSize={tileSize}
        overlap={overlap}
        onDone={refresh}
        onError={setError}
      /></details>
    </main>
  );
}
