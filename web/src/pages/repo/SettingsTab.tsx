import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { hub } from "../../api/hub";
import type { Dependent, Repo } from "../../api/types";
import { ErrorBox, Spinner, TypeBadge, useToast } from "../../components/ui";
import { hubLink, short } from "../../util";

export function SettingsTab({ repo, onChanged }: { repo: Repo; onChanged: () => void }) {
  const toast = useToast();
  const navigate = useNavigate();
  const [description, setDescription] = useState(repo.description);
  const [tags, setTags] = useState(repo.tags.join(", "));
  const [readme, setReadme] = useState(repo.readme);
  const [dependents, setDependents] = useState<Dependent[] | null>(null);
  const [confirmName, setConfirmName] = useState("");
  const [error, setError] = useState<unknown>(null);

  useEffect(() => {
    hub.dependents(repo.owner, repo.handle).then(setDependents, setError);
  }, [repo.owner, repo.handle]);

  const save = async (patch: Partial<Repo>) => {
    try {
      await hub.updateRepo(repo.owner, repo.handle, patch);
      toast("Saved");
      onChanged();
    } catch (e) {
      setError(e);
    }
  };

  const remove = async () => {
    try {
      await hub.deleteRepo(repo.owner, repo.handle);
      toast(`Deleted ${repo.full_name}`);
      navigate("/hub");
    } catch (e) {
      setError(e);
    }
  };

  return (
    <div className="settings-grid">
      <ErrorBox error={error} />
      <section className="card pad-lg">
        <h3>Metadata</h3>
        <p className="muted small">Metadata is not versioned; file changes are.</p>
        <label className="field">
          <span>Description</span>
          <input value={description} onChange={(e) => setDescription(e.target.value)} />
        </label>
        <label className="field">
          <span>Tags</span>
          <input value={tags} onChange={(e) => setTags(e.target.value)} placeholder="comma, separated" />
        </label>
        <label className="field">
          <span>Readme</span>
          <textarea rows={6} value={readme} onChange={(e) => setReadme(e.target.value)} />
        </label>
        <button
          className="btn btn-primary"
          onClick={() =>
            save({
              description,
              readme,
              tags: tags.split(",").map((t) => t.trim()).filter(Boolean),
            })
          }
        >
          Save metadata
        </button>
      </section>

      <section className="card pad-lg">
        <h3>Used by</h3>
        <p className="muted small">Repos whose latest commit links to {repo.full_name}.</p>
        {dependents === null ? (
          <Spinner />
        ) : dependents.length === 0 ? (
          <p className="muted">No dependents.</p>
        ) : (
          <ul className="plain">
            {dependents.map((d) => (
              <li key={`${d.owner}/${d.handle}/${d.path}`}>
                <TypeBadge type={d.repo_type} />{" "}
                <Link to={hubLink(d.owner, d.handle, { path: d.path })}>
                  {d.owner}/{d.handle}
                </Link>{" "}
                <code className="muted">{d.path}</code>{" "}
                <span className="muted small">{d.pinned_commit_hash ? `pinned @${short(d.pinned_commit_hash)}` : "follows latest"}</span>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="card pad-lg danger-zone">
        <h3>Danger zone</h3>
        <div className="row gap">
          <button className="btn" onClick={() => save({ is_archived: !repo.is_archived })}>
            {repo.is_archived ? "Unarchive" : "Archive"}
          </button>
          <span className="muted small">Archived repos are hidden from lists and search but can still be pulled.</span>
        </div>
        <hr />
        <p className="small">
          Deleting removes the repo and its whole history. Type <code>{repo.handle}</code> to confirm.
        </p>
        <div className="row gap">
          <input value={confirmName} onChange={(e) => setConfirmName(e.target.value)} aria-label="Confirm repo name" />
          <button className="btn btn-danger" disabled={confirmName !== repo.handle} onClick={remove}>
            Delete repo
          </button>
        </div>
      </section>
    </div>
  );
}
