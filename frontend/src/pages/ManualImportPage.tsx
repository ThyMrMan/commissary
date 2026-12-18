import { useEffect, useState } from 'react';
import { api, fmtBytes, type Library } from '../api';

interface DirEntry {
  name: string;
  path: string;
  is_dir: boolean;
  size_bytes: number;
}

interface PreviewItem {
  src_path: string;
  filename: string;
  size_bytes: number;
  season?: number | null;
  episode?: number | null;
  absolute?: number | null;
  plan: { action: string; dest_path?: string; reason?: string };
}

interface Props {
  libraries: Library[];
  notify: (msg: string) => void;
}

export default function ManualImportPage({ libraries, notify }: Props) {
  const [roots, setRoots] = useState<string[]>([]);
  const [currentPath, setCurrentPath] = useState('');
  const [entries, setEntries] = useState<DirEntry[]>([]);

  const [sourcePath, setSourcePath] = useState('');
  const [scope, setScope] = useState<'movie' | 'show'>('show');
  const [libraryId, setLibraryId] = useState<number>(libraries[0]?.id || 0);
  const [tmdbId, setTmdbId] = useState('');
  const [title, setTitle] = useState('');
  const [year, setYear] = useState('');
  const [seasonOverride, setSeasonOverride] = useState('');
  const [previews, setPreviews] = useState<PreviewItem[]>([]);

  const browse = async (p: string) => {
    try {
      const res = await api<{ path: string; entries: DirEntry[] }>(
        `/api/manual-import/browse?path=${encodeURIComponent(p)}`,
      );
      setCurrentPath(res.path);
      setEntries(res.entries);
    } catch (err) {
      notify((err as Error).message);
    }
  };

  useEffect(() => {
    void (async () => {
      const r = await api<{ roots: string[] }>('/api/manual-import/roots');
      setRoots(r.roots);
      if (r.roots[0]) {
        await browse(r.roots[0]);
      }
    })();
  }, []);

  const runPreview = async () => {
    if (!sourcePath || !tmdbId || !title || !libraryId) {
      notify('Pick a source path, target library, TMDB ID, and title first');
      return;
    }
    try {
      const res = await api<{ items: PreviewItem[] }>('/api/manual-import/preview', {
        method: 'POST',
        body: JSON.stringify({
          source_path: sourcePath,
          scope,
          library_id: Number(libraryId),
          tmdb_id: Number(tmdbId),
          title,
          year: year ? Number(year) : null,
          season_override: seasonOverride ? Number(seasonOverride) : null,
        }),
      });
      setPreviews(res.items);
    } catch (err) {
      notify((err as Error).message);
    }
  };

  const execute = async () => {
    try {
      const res = await api<{
        status?: string;
        imported?: number;
        failed?: number;
        message?: string;
      }>('/api/manual-import/execute', {
        method: 'POST',
        body: JSON.stringify({ library_id: Number(libraryId), items: previews }),
      });
      if (res.status === 'running') {
        notify(res.message || 'Import running in background — check Wishlist & Activity');
      } else {
        notify(`Imported ${res.imported ?? 0} file(s), ${res.failed ?? 0} failed`);
      }
      setPreviews([]);
    } catch (err) {
      notify((err as Error).message);
    }
  };

  return (
    <div>
      <div className="page-head">
        <h1>Manual Folder &amp; File Import</h1>
        <div className="row">
          {roots.map((r) => (
            <button key={r} className="btn btn-sm" onClick={() => browse(r)}>
              {r}
            </button>
          ))}
        </div>
      </div>

      <div className="card">
        <div className="row" style={{ justifyContent: 'space-between', marginBottom: 10 }}>
          <code>{currentPath || '(no download folder accessible)'}</code>
          {currentPath && (
            <button className="btn btn-sm btn-primary" onClick={() => setSourcePath(currentPath)}>
              Select This Folder
            </button>
          )}
        </div>
        <table>
          <thead>
            <tr>
              <th>Name</th>
              <th>Size</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {entries.map((e) => (
              <tr key={e.path}>
                <td>
                  {e.is_dir ? (
                    <button className="btn btn-sm" onClick={() => browse(e.path)}>
                      📁 {e.name}
                    </button>
                  ) : (
                    e.name
                  )}
                </td>
                <td>{e.is_dir ? 'Folder' : fmtBytes(e.size_bytes)}</td>
                <td>
                  <button className="btn btn-sm" onClick={() => setSourcePath(e.path)}>
                    Select
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="card">
        <h2 style={{ marginTop: 0 }}>Import Target</h2>
        <div className="form-grid">
          <label className="field">
            Selected File or Folder
            <input value={sourcePath} onChange={(e) => setSourcePath(e.target.value)} />
          </label>
          <label className="field">
            Media Type
            <select value={scope} onChange={(e) => setScope(e.target.value as 'movie' | 'show')}>
              <option value="show">TV / Anime (supports fansub folders)</option>
              <option value="movie">Movie</option>
            </select>
          </label>
          <label className="field">
            Target Library
            <select value={libraryId} onChange={(e) => setLibraryId(Number(e.target.value))}>
              {libraries
                .filter((l) => l.kind === scope)
                .map((l) => (
                  <option key={l.id} value={l.id}>
                    {l.name} ({l.root_path})
                  </option>
                ))}
            </select>
          </label>
          <label className="field">
            TMDB ID
            <input value={tmdbId} onChange={(e) => setTmdbId(e.target.value)} placeholder="e.g. 37854" />
          </label>
          <label className="field">
            Title
            <input value={title} onChange={(e) => setTitle(e.target.value)} placeholder="e.g. One Piece" />
          </label>
          <label className="field">
            Year
            <input value={year} onChange={(e) => setYear(e.target.value)} placeholder="e.g. 1999" />
          </label>
          {scope === 'show' && (
            <label className="field">
              Season Override (optional)
              <input
                value={seasonOverride}
                onChange={(e) => setSeasonOverride(e.target.value)}
                placeholder="blank = auto-detect"
              />
            </label>
          )}
        </div>
        <div className="row" style={{ marginTop: 12 }}>
          <button className="btn btn-primary" onClick={runPreview}>
            Preview Import Plan
          </button>
          {previews.length > 0 && (
            <button className="btn btn-primary" onClick={execute}>
              Import {previews.length} File(s)
            </button>
          )}
        </div>

        {previews.length > 0 && (
          <table style={{ marginTop: 14 }}>
            <thead>
              <tr>
                <th>Source</th>
                <th>Detected</th>
                <th>Destination</th>
              </tr>
            </thead>
            <tbody>
              {previews.map((p, idx) => (
                <tr key={idx}>
                  <td>{p.filename}</td>
                  <td>
                    {p.season != null && p.episode != null
                      ? `S${String(p.season).padStart(2, '0')}E${String(p.episode).padStart(2, '0')}`
                      : '—'}
                    {p.absolute != null ? ` (Abs ${p.absolute})` : ''}
                  </td>
                  <td>
                    {p.plan.dest_path ? (
                      <code>{p.plan.dest_path}</code>
                    ) : (
                      <span className="badge badge-err">{p.plan.reason}</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
