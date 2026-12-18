import { useEffect, useState } from 'react';
import { api, fmtBytes, type Library, type User } from '../api';

interface MovieRow {
  id: number;
  tmdb_id?: number | null;
  title: string;
  year?: number | null;
  library_name?: string;
  has_file: number;
  quality_label?: string;
  resolution?: string;
  size_bytes?: number;
  import_locked?: number;
}

interface ShowRow {
  id: number;
  tmdb_id?: number | null;
  tvdb_id?: number | null;
  title: string;
  year?: number | null;
  library_name?: string;
  series_type: string;
  numbering_source: string;
  owned_episodes: number;
  total_episodes: number;
  import_locked?: number;
}

interface EpisodeRow {
  id: number;
  season_number: number;
  episode_number: number;
  absolute_number?: number | null;
  title?: string;
  has_file: number;
  quality_label?: string;
  file_path?: string;
}

interface Props {
  user: User;
  libraries: Library[];
  notify: (msg: string) => void;
}

export default function LibraryPage({ user, libraries, notify }: Props) {
  const [kind, setKind] = useState<'movie' | 'show'>('movie');
  const [libFilter, setLibFilter] = useState<string>('');
  const [search, setSearch] = useState('');
  const [movies, setMovies] = useState<MovieRow[]>([]);
  const [shows, setShows] = useState<ShowRow[]>([]);

  const [detailShow, setDetailShow] = useState<{
    show: ShowRow;
    episodes: EpisodeRow[];
    overrides: Record<string, unknown> | null;
  } | null>(null);
  const [packPref, setPackPref] = useState('auto');
  const [numSrc, setNumSrc] = useState('tmdb');
  const [rgAllow, setRgAllow] = useState('');
  const [rgBlock, setRgBlock] = useState('');
  const [aliases, setAliases] = useState('');
  const [locked, setLocked] = useState(false);
  const [renamePreview, setRenamePreview] = useState<Array<{ from: string; to: string }> | null>(null);

  const load = async () => {
    const qs = new URLSearchParams();
    if (libFilter) qs.set('library_id', libFilter);
    if (search.trim()) qs.set('q', search.trim());
    if (kind === 'movie') {
      const res = await api<{ movies: MovieRow[] }>(`/api/library/movies?${qs}`);
      setMovies(res.movies);
    } else {
      const res = await api<{ shows: ShowRow[] }>(`/api/library/shows?${qs}`);
      setShows(res.shows);
    }
  };

  useEffect(() => {
    void load();
  }, [kind, libFilter]);

  const openShow = async (showId: number) => {
    const res = await api<{
      show: ShowRow;
      episodes: EpisodeRow[];
      overrides: Record<string, unknown> | null;
    }>(`/api/library/shows/${showId}`);
    setDetailShow(res);
    setRenamePreview(null);
    const ovr = res.overrides || {};
    setPackPref(String(ovr.pack_preference || 'auto'));
    setNumSrc(String(ovr.numbering_source || res.show.numbering_source || 'tmdb'));
    setRgAllow((JSON.parse(String(ovr.release_group_allow_json || '[]')) as string[]).join(', '));
    setRgBlock((JSON.parse(String(ovr.release_group_block_json || '[]')) as string[]).join(', '));
    setAliases((JSON.parse(String(ovr.manual_aliases_json || '[]')) as string[]).join(', '));
    setLocked(Boolean(ovr.import_locked ?? res.show.import_locked));
  };

  const saveOverrides = async () => {
    if (!detailShow?.show.tmdb_id) {
      notify('Show needs a TMDB ID before saving overrides');
      return;
    }
    const split = (s: string) =>
      s
        .split(',')
        .map((x) => x.trim())
        .filter(Boolean);
    await api(`/api/library/overrides/show/${detailShow.show.tmdb_id}`, {
      method: 'PUT',
      body: JSON.stringify({
        pack_preference: packPref,
        numbering_source: numSrc,
        release_group_allow: split(rgAllow),
        release_group_block: split(rgBlock),
        manual_aliases: split(aliases),
        import_locked: locked,
      }),
    });
    notify('Saved title overrides');
    await openShow(detailShow.show.id);
  };

  const syncTvdb = async () => {
    if (!detailShow) return;
    try {
      const res = await api<{ episodes_synced: number }>(
        `/api/library/shows/${detailShow.show.id}/sync-tvdb`,
        { method: 'POST' },
      );
      notify(`Synced ${res.episodes_synced} episode(s) from TVDB`);
      await openShow(detailShow.show.id);
    } catch (err) {
      notify((err as Error).message);
    }
  };

  const previewRenames = async () => {
    if (!detailShow) return;
    const res = await api<{ changes: Array<{ from: string; to: string }> }>(
      `/api/library/shows/${detailShow.show.id}/rename-preview`,
      { method: 'POST' },
    );
    setRenamePreview(res.changes);
  };

  const applyRenames = async () => {
    if (!detailShow) return;
    const res = await api<{ renamed: number; errors: string[] }>(
      `/api/library/shows/${detailShow.show.id}/rename`,
      { method: 'POST' },
    );
    notify(`Renamed ${res.renamed} file(s)${res.errors.length ? ` (${res.errors.length} error(s))` : ''}`);
    setRenamePreview(null);
    await openShow(detailShow.show.id);
  };

  return (
    <div>
      <div className="page-head">
        <h1>Library</h1>
        <div className="row">
          <button
            className={`btn btn-sm ${kind === 'movie' ? 'btn-primary' : ''}`}
            onClick={() => {
              setKind('movie');
              setLibFilter('');
            }}
          >
            Movies
          </button>
          <button
            className={`btn btn-sm ${kind === 'show' ? 'btn-primary' : ''}`}
            onClick={() => {
              setKind('show');
              setLibFilter('');
            }}
          >
            TV &amp; Anime
          </button>
          <select value={libFilter} onChange={(e) => setLibFilter(e.target.value)}>
            <option value="">All libraries</option>
            {libraries
              .filter((l) => l.kind === kind)
              .map((l) => (
                <option key={l.id} value={l.id}>
                  {l.name}
                </option>
              ))}
          </select>
          <input
            placeholder="Filter…"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && void load()}
          />
          <button className="btn btn-sm" onClick={load}>
            Filter
          </button>
        </div>
      </div>

      <div className="card">
        {kind === 'movie' ? (
          movies.length === 0 ? (
            <p style={{ color: 'var(--muted)', margin: 0 }}>
              No movies indexed yet. Link your Plex sections in Settings and run Plex Sync.
            </p>
          ) : (
            <table>
              <thead>
                <tr>
                  <th>Title</th>
                  <th>Library</th>
                  <th>Quality</th>
                  <th>Size</th>
                </tr>
              </thead>
              <tbody>
                {movies.map((m) => (
                  <tr key={m.id}>
                    <td>
                      <strong>{m.title}</strong> {m.year ? `(${m.year})` : ''}
                    </td>
                    <td>{m.library_name || '—'}</td>
                    <td>
                      <span className="badge badge-ok">
                        {m.quality_label || m.resolution || (m.has_file ? 'Owned' : 'Missing')}
                      </span>
                    </td>
                    <td>{fmtBytes(m.size_bytes)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )
        ) : shows.length === 0 ? (
          <p style={{ color: 'var(--muted)', margin: 0 }}>
            No shows indexed yet. Link your Plex sections in Settings and run Plex Sync.
          </p>
        ) : (
          <table>
            <thead>
              <tr>
                <th>Show</th>
                <th>Library</th>
                <th>Order</th>
                <th>Episodes</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {shows.map((s) => (
                <tr key={s.id}>
                  <td>
                    <strong>{s.title}</strong> {s.year ? `(${s.year})` : ''}
                  </td>
                  <td>{s.library_name || '—'}</td>
                  <td>
                    <span className="badge">{s.numbering_source.toUpperCase()}</span>{' '}
                    <span className="badge">{s.series_type}</span>
                  </td>
                  <td>
                    {s.owned_episodes} / {s.total_episodes}
                  </td>
                  <td>
                    <button className="btn btn-sm" onClick={() => openShow(s.id)}>
                      Manage
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {detailShow && (
        <div className="modal-backdrop" onClick={() => setDetailShow(null)}>
          <div className="modal" onClick={(e) => e.stopPropagation()}>
            <div className="page-head" style={{ marginBottom: 12 }}>
              <h2 style={{ margin: 0 }}>
                {detailShow.show.title} {detailShow.show.year ? `(${detailShow.show.year})` : ''}
              </h2>
              <button className="btn btn-sm" onClick={() => setDetailShow(null)}>
                Close
              </button>
            </div>

            {user.is_admin && (
              <div className="card">
                <h3 style={{ marginTop: 0 }}>Per-Title Overrides &amp; Tools</h3>
                <div className="form-grid">
                  <label className="field">
                    Season Pack Preference
                    <select value={packPref} onChange={(e) => setPackPref(e.target.value)}>
                      <option value="auto">Follow global/profile</option>
                      <option value="prefer_packs">Prefer season packs</option>
                      <option value="prefer_episodes">Prefer individual episodes</option>
                      <option value="packs_only">Season packs only (always)</option>
                      <option value="only">Season packs only — wait for finished season</option>
                      <option value="episodes_only">Individual episodes only</option>
                    </select>
                  </label>
                  <label className="field">
                    Episode Numbering Source
                    <select value={numSrc} onChange={(e) => setNumSrc(e.target.value)}>
                      <option value="tmdb">TMDB</option>
                      <option value="tvdb">TVDB v4</option>
                    </select>
                  </label>
                  <label className="field">
                    Release Group Allowlist (comma-separated)
                    <input value={rgAllow} onChange={(e) => setRgAllow(e.target.value)} />
                  </label>
                  <label className="field">
                    Release Group Blocklist (comma-separated)
                    <input value={rgBlock} onChange={(e) => setRgBlock(e.target.value)} />
                  </label>
                  <label className="field">
                    Manual Aliases (comma-separated)
                    <input value={aliases} onChange={(e) => setAliases(e.target.value)} />
                  </label>
                  <label className="row" style={{ marginTop: 18 }}>
                    <input
                      type="checkbox"
                      checked={locked}
                      onChange={(e) => setLocked(e.target.checked)}
                    />
                    Import-lock title (skip automatic replacements &amp; renames)
                  </label>
                </div>
                <div className="row" style={{ marginTop: 12 }}>
                  <button className="btn btn-primary btn-sm" onClick={saveOverrides}>
                    Save Overrides
                  </button>
                  <button className="btn btn-sm" onClick={syncTvdb}>
                    Sync TVDB Numbering
                  </button>
                  <button className="btn btn-sm" onClick={previewRenames}>
                    Preview File Renames
                  </button>
                </div>

                {renamePreview && (
                  <div style={{ marginTop: 12 }}>
                    {renamePreview.length === 0 ? (
                      <p style={{ color: 'var(--accent)', margin: 0 }}>
                        All files already match the library template.
                      </p>
                    ) : (
                      <>
                        <p style={{ margin: '6px 0' }}>{renamePreview.length} file(s) to rename:</p>
                        <ul style={{ fontSize: '0.8rem', maxHeight: 150, overflow: 'auto' }}>
                          {renamePreview.map((c, i) => (
                            <li key={i}>
                              <code>{c.from}</code> → <code>{c.to}</code>
                            </li>
                          ))}
                        </ul>
                        <button className="btn btn-primary btn-sm" onClick={applyRenames}>
                          Apply Renames
                        </button>
                      </>
                    )}
                  </div>
                )}
              </div>
            )}

            <h3>Episodes ({detailShow.episodes.length})</h3>
            <table>
              <thead>
                <tr>
                  <th>Ep</th>
                  <th>Abs</th>
                  <th>Title</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                {detailShow.episodes.map((ep) => (
                  <tr key={ep.id}>
                    <td>
                      S{String(ep.season_number).padStart(2, '0')}E
                      {String(ep.episode_number).padStart(2, '0')}
                    </td>
                    <td>{ep.absolute_number ?? '—'}</td>
                    <td>{ep.title || '—'}</td>
                    <td>
                      <span className={`badge ${ep.has_file ? 'badge-ok' : ''}`}>
                        {ep.has_file ? ep.quality_label || 'Owned' : 'Missing'}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
