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
      <div style={{ display: "flex", gap: "1rem", alignItems: "baseline", flexWrap: "wrap" }}>
        <h1 style={{ margin: 0 }}>Projects</h1>
        <Link to="/models" className="guest-hidden">
          Models
        </Link>
      </div>
      <p className="muted">
        One project = one cluster folder of SVS files, or converted stacks from a LIF file. Original images stay
        read-only on the cluster.
      </p>
      {error && <div className="status-pill bad">{error}</div>}
      <div className="gallery">
        {projects.map((p) => (
          <Link key={p.id} to={`/projects/${p.id}`} className="card" style={{ textDecoration: "none", color: "inherit" }}>
            <strong>{p.name}</strong>
            
            <div className="muted">
              {p.stack_count} stacks · {p.workflow === "instance_masks" ? "instance masks" : "two-model"} · updated {p.updated_at}
            </div>
          </Link>
        ))}
      </div>

      <details className="project-tools guest-hidden"><summary>Add project</summary><form className="card" style={{ marginTop: "1.5rem", maxWidth: 720, display: "grid", gap: "0.5rem" }} onSubmit={create}>
        <h3>Register project from cluster folder</h3>
        <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Project name" required />
        <div style={{ display: "flex", gap: "0.5rem" }}>
          <input style={{ flex: 1 }} value={folder} onChange={(e) => setFolder(e.target.value)} placeholder="Permitted source folder" required />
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
          <div style={{ display: "flex", gap: "0.75rem", flexWrap: "wrap" }}>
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
