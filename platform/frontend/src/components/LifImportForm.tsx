import { FormEvent, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../lib/api";

type LifEntry = {
  name: string;
  path: string;
  is_dir: boolean;
  is_lif: boolean;
};

type LifBrowse = {
  path: string;
  entries: LifEntry[];
};

type LifRoots = {
  roots: string[];
};

type LifImportFormProps = {
  mode: "create" | "import";
  projectId?: string;
  tileSize?: number;
  overlap?: number;
  onDone: () => Promise<void> | void;
  onError: (message: string) => void;
};

export default function LifImportForm({
  mode,
  projectId,
  tileSize = 4096,
  overlap = 512,
  onDone,
  onError,
}: LifImportFormProps) {
  const navigate = useNavigate();
  const [name, setName] = useState("");
  const [lifPath, setLifPath] = useState("");
  const [browsePath, setBrowsePath] = useState("");
  const [entries, setEntries] = useState<LifEntry[]>([]);
  const [roots, setRoots] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api<LifRoots>("/api/lif/import-roots")
      .then((res) => setRoots(res.roots))
      .catch(() => setRoots([]));
  }, [onError]);

  async function browse(path: string) {
    const res = await api<LifBrowse>("/api/lif/browse", {
      method: "POST",
      body: JSON.stringify({ path }),
    });
    setBrowsePath(res.path);
    setEntries(res.entries);
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    try {
      if (mode === "create") {
        const created = await api<{ id: string }>("/api/projects/lif", {
          method: "POST",
          body: JSON.stringify({
            name,
            lif_path: lifPath,
            detector_tile_size: tileSize,
            detector_overlap: overlap,
            workflow: "instance_masks",
          }),
        });
        setName("");
        setLifPath("");
        await onDone();
        navigate(`/projects/${created.id}/instances`);
        return;
      }
      if (!projectId) throw new Error("Project is required");
      await api(`/api/projects/${projectId}/lif-import`, {
        method: "POST",
        body: JSON.stringify({ lif_path: lifPath }),
      });
      await onDone();
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="card" style={{ display: "grid", gap: "0.5rem", maxWidth: 720 }} onSubmit={(e) => void submit(e)}>
      <h3>{mode === "create" ? "Create project from a LIF file" : "Import another LIF file"}</h3>
      <p className="help">
        The original LIF stays read-only. PixCell converts stacks into this project and opens the instance-mask
        workflow for proposal review.
      </p>
      {mode === "create" && (
        <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Project name" required />
      )}
      <div style={{ display: "flex", gap: "0.5rem" }}>
        <input
          style={{ flex: 1 }}
          value={lifPath}
          onChange={(e) => setLifPath(e.target.value)}
          placeholder="LIF file path"
          required
        />
        <button
          type="button"
          disabled={!roots.length}
          onClick={() => void browse(browsePath || roots[0] || "").catch((err: Error) => onError(err.message))}
        >
          Browse LIF
        </button>
      </div>
      {!roots.length && <p className="help">No LIF import roots are configured for this instance.</p>}
      {browsePath && (
        <div className="help">
          Browsing <code>{browsePath}</code>
          <ul>
            {entries.map((entry) => (
              <li key={entry.path}>
                {entry.is_dir ? (
                  <button type="button" onClick={() => void browse(entry.path).catch((err: Error) => onError(err.message))}>
                    {entry.name}
                  </button>
                ) : (
                  <button type="button" onClick={() => setLifPath(entry.path)}>
                    {entry.name}
                  </button>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
      <button className="primary" type="submit" disabled={busy || !lifPath || (mode === "create" && !name)}>
        {busy ? "Converting LIF stacks…" : mode === "create" ? "Create LIF project" : "Import LIF stacks"}
      </button>
    </form>
  );
}
