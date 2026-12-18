import { useEffect, useMemo, useState } from 'react';
import { api, fmtBytes, type Library, type User } from '../api';
import ReleaseSearchModal, { type ReleaseSearchTarget } from '../components/ReleaseSearchModal';

interface MovieRow {
  id: number;
  tmdb_id?: number | null;
  library_id?: number | null;
  title: string;
  year?: number | null;
  library_name?: string;
  has_file: number;
  file_path?: string | null;
  quality_label?: string;
  resolution?: string;
  size_bytes?: number;
  import_locked?: number;
}

interface ShowRow {
  id: number;
  tmdb_id?: number | null;
  tvdb_id?: number | null;
  library_id?: number | null;
  title: string;
  year?: number | null;
  status?: string | null;
  library_name?: string;
  series_type: string;
  numbering_source: string;
  monitored: number;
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

  // Shared release search / replace modal
  const [searchTarget, setSearchTarget] = useState<ReleaseSearchTarget | null>(null);

  // Movie detail modal
  const [detailMovie, setDetailMovie] = useState<{
    movie: MovieRow;
    overrides: Record<string, unknown> | null;
  } | null>(null);

  // Show detail modal
  const [detailShow, setDetailShow] = useState<{
    show: ShowRow;
    episodes: EpisodeRow[];
    overrides: Record<string, unknown> | null;
  } | null>(null);

  // Shared overrides & move state
  const [packPref, setPackPref] = useState('auto');
  const [numSrc, setNumSrc] = useState('tmdb');
  const [rgAllow, setRgAllow] = useState('');
  const [rgBlock, setRgBlock] = useState('');
  const [aliases, setAliases] = useState('');
  const [locked, setLocked] = useState(false);
  const [moveTargetLib, setMoveTargetLib] = useState<number | ''>('');
  const [moveFilesOnDisk, setMoveFilesOnDisk] = useState(true);
  const [moving, setMoving] = useState(false);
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

  const populateOverrides = (ovr: Record<string, unknown> | null, fallbackLocked?: number, fallbackNum?: string) => {
    const o = ovr || {};
    setPackPref(String(o.pack_preference || 'auto'));
    setNumSrc(String(o.numbering_source || fallbackNum || 'tmdb'));
    setRgAllow((JSON.parse(String(o.release_group_allow_json || '[]')) as string[]).join(', '));
    setRgBlock((JSON.parse(String(o.release_group_block_json || '[]')) as string[]).join(', '));
    setAliases((JSON.parse(String(o.manual_aliases_json || '[]')) as string[]).join(', '));
    setLocked(Boolean(o.import_locked ?? fallbackLocked));
  };

  const openMovie = async (movieId: number) => {
    const res = await api<{ movie: MovieRow; overrides: Record<string, unknown> | null }>(
      `/api/library/movies/${movieId}`,
    );
    setDetailMovie(res);
    setMoveTargetLib(res.movie.library_id ?? '');
    setMoveFilesOnDisk(true);
    populateOverrides(res.overrides, res.movie.import_locked);
  };

  const openShow = async (showId: number) => {
    const res = await api<{
      show: ShowRow;
      episodes: EpisodeRow[];
      overrides: Record<string, unknown> | null;
    }>(`/api/library/shows/${showId}`);
    setDetailShow(res);
    setRenamePreview(null);
    setMoveTargetLib(res.show.library_id ?? '');
    setMoveFilesOnDisk(true);
    populateOverrides(res.overrides, res.show.import_locked, res.show.numbering_source);
  };

  const saveOverrides = async (entityKind: 'movie' | 'show', tmdbId: number | null | undefined) => {
    if (!tmdbId) {
      notify('Title needs a TMDB ID before saving overrides');
      return;
    }
    const split = (s: string) =>
      s
        .split(',')
        .map((x) => x.trim())
        .filter(Boolean);
    await api(`/api/library/overrides/${entityKind}/${tmdbId}`, {
      method: 'PUT',
      body: JSON.stringify({
        pack_preference: entityKind === 'show' ? packPref : 'auto',
        numbering_source: entityKind === 'show' ? numSrc : null,
        release_group_allow: split(rgAllow),
        release_group_block: split(rgBlock),
        manual_aliases: split(aliases),
        import_locked: locked,
      }),
    });
    notify('Saved title overrides');
    if (entityKind === 'movie' && detailMovie) await openMovie(detailMovie.movie.id);
    if (entityKind === 'show' && detailShow) await openShow(detailShow.show.id);
  };

  const moveLibrary = async (entityKind: 'movie' | 'show', entityId: number) => {
    if (!moveTargetLib) {
      notify('Pick a destination library first');
      return;
    }
    setMoving(true);
    try {
      const path =
        entityKind === 'movie'
          ? `/api/library/movies/${entityId}/move`
          : `/api/library/shows/${entityId}/move`;
      const res = await api<{
        target_library: string;
        moved_files: number;
        skipped_missing: number;
        errors: string[];
      }>(path, {
        method: 'POST',
        body: JSON.stringify({
          target_library_id: Number(moveTargetLib),
          move_files: moveFilesOnDisk,
        }),
      });
      const extra = res.skipped_missing
        ? ` (${res.skipped_missing} file(s) not mounted locally — library updated in DB)`
        : '';
      notify(`Moved to ${res.target_library} (${res.moved_files} file(s) moved)${extra}`);
      await load();
      if (entityKind === 'movie') await openMovie(entityId);
      else await openShow(entityId);
    } catch (err) {
      notify((err as Error).message);
    } finally {
      setMoving(false);
    }
  };

  const toggleMonitor = async (show: ShowRow) => {
    const next = !show.monitored;
    await api(`/api/library/shows/${show.id}/monitor`, {
      method: 'PATCH',
      body: JSON.stringify({ monitored: next }),
    });
    notify(
      next
        ? `Monitoring "${show.title}" for newly aired episodes`
        : `Stopped monitoring "${show.title}"`,
    );
    await load();
    if (detailShow && detailShow.show.id === show.id) {
      await openShow(show.id);
    }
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

  const groupedSeasons = useMemo(() => {
    if (!detailShow) return [];
    const map = new Map<number, EpisodeRow[]>();
    for (const ep of detailShow.episodes) {
      const list = map.get(ep.season_number) || [];
      list.push(ep);
      map.set(ep.season_number, list);
    }
    return Array.from(map.entries()).sort((a, b) => a[0] - b[0]);
  }, [detailShow]);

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
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {movies.map((m) => (
                  <tr key={m.id}>
                    <td>
                      <button
                        className="btn btn-sm"
                        style={{ background: 'transparent', border: 0, padding: 0, fontWeight: 600, textAlign: 'left' }}
                        onClick={() => openMovie(m.id)}
                      >
                        {m.title} {m.year ? `(${m.year})` : ''}
                      </button>
                    </td>
                    <td>{m.library_name || '—'}</td>
                    <td>
                      <span className="badge badge-ok">
                        {m.quality_label || m.resolution || (m.has_file ? 'Owned' : 'Missing')}
                      </span>
                    </td>
                    <td>{fmtBytes(m.size_bytes)}</td>
                    <td>
                      <div className="row">
                        <button className="btn btn-sm" onClick={() => openMovie(m.id)}>
                          Manage
                        </button>
                        {user.is_admin && m.tmdb_id && (
                          <button
                            className="btn btn-primary btn-sm"
                            onClick={() =>
                              setSearchTarget({
                                scope: 'movie',
                                tmdb_id: m.tmdb_id!,
                                title: m.title,
                                year: m.year,
                                target_library_id: m.library_id ?? null,
                                forceReplace: Boolean(m.has_file),
                              })
                            }
                          >
                            {m.has_file ? 'Replace' : 'Search'}
                          </button>
                        )}
                      </div>
                    </td>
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
                <th>Tracking</th>
                <th>Episodes</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {shows.map((s) => (
                <tr key={s.id}>
                  <td>
                    <button
                      className="btn btn-sm"
                      style={{ background: 'transparent', border: 0, padding: 0, fontWeight: 600, textAlign: 'left' }}
                      onClick={() => openShow(s.id)}
                    >
                      {s.title} {s.year ? `(${s.year})` : ''}
                    </button>
                    {s.status && <div className="media-sub">{s.status}</div>}
                  </td>
                  <td>{s.library_name || '—'}</td>
                  <td>
                    <span className="badge">{s.numbering_source.toUpperCase()}</span>{' '}
                    <span className="badge">{s.series_type}</span>
                  </td>
                  <td>
                    {user.is_admin ? (
                      <button
                        className={`btn btn-sm ${s.monitored ? 'btn-primary' : ''}`}
                        onClick={() => toggleMonitor(s)}
                      >
                        {s.monitored ? 'Monitored' : 'Unmonitored'}
                      </button>
                    ) : (
                      <span className={`badge ${s.monitored ? 'badge-ok' : ''}`}>
                        {s.monitored ? 'Monitored' : 'Unmonitored'}
                      </span>
                    )}
                  </td>
                  <td>
                    {s.owned_episodes} / {s.total_episodes}
                  </td>
                  <td>
                    <div className="row">
                      <button className="btn btn-sm" onClick={() => openShow(s.id)}>
                        Manage / Episodes
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {/* Movie Manage / Replace / Move Modal */}
      {detailMovie && (
        <div className="modal-backdrop" onClick={() => setDetailMovie(null)}>
          <div className="modal" onClick={(e) => e.stopPropagation()}>
            <div className="page-head" style={{ marginBottom: 12 }}>
              <div>
                <h2 style={{ margin: 0 }}>
                  {detailMovie.movie.title}{' '}
                  {detailMovie.movie.year ? `(${detailMovie.movie.year})` : ''}
                </h2>
                <div className="media-sub">
                  {detailMovie.movie.library_name || 'No library'} ·{' '}
                  {detailMovie.movie.quality_label || detailMovie.movie.resolution || 'Unknown'} ·{' '}
                  {fmtBytes(detailMovie.movie.size_bytes)}
                </div>
              </div>
              <div className="row">
                {user.is_admin && detailMovie.movie.tmdb_id && (
                  <button
                    className="btn btn-primary btn-sm"
                    onClick={() =>
                      setSearchTarget({
                        scope: 'movie',
                        tmdb_id: detailMovie.movie.tmdb_id!,
                        title: detailMovie.movie.title,
                        year: detailMovie.movie.year,
                        target_library_id: detailMovie.movie.library_id ?? null,
                        forceReplace: Boolean(detailMovie.movie.has_file),
                      })
                    }
                  >
                    Search &amp; Replace Release
                  </button>
                )}
                <button className="btn btn-sm" onClick={() => setDetailMovie(null)}>
                  Close
                </button>
              </div>
            </div>

            {detailMovie.movie.file_path && (
              <div className="card" style={{ fontSize: '0.82rem' }}>
                <strong>Current file:</strong> <code>{detailMovie.movie.file_path}</code>
              </div>
            )}

            {user.is_admin && (
              <>
                <div className="card">
                  <h3 style={{ marginTop: 0 }}>Move to Another Library</h3>
                  <div className="row">
                    <select
                      value={moveTargetLib}
                      onChange={(e) => setMoveTargetLib(e.target.value ? Number(e.target.value) : '')}
                    >
                      {libraries
                        .filter((l) => l.kind === 'movie')
                        .map((l) => (
                          <option key={l.id} value={l.id}>
                            {l.name} ({l.root_path})
                          </option>
                        ))}
                    </select>
                    <label className="row" style={{ fontSize: '0.84rem' }}>
                      <input
                        type="checkbox"
                        checked={moveFilesOnDisk}
                        onChange={(e) => setMoveFilesOnDisk(e.target.checked)}
                      />
                      Also move file on disk
                    </label>
                    <button
                      className="btn btn-primary btn-sm"
                      disabled={moving || moveTargetLib === detailMovie.movie.library_id}
                      onClick={() => moveLibrary('movie', detailMovie.movie.id)}
                    >
                      {moving ? 'Moving…' : 'Move Library'}
                    </button>
                  </div>
                </div>

                <div className="card">
                  <h3 style={{ marginTop: 0 }}>Per-Movie Overrides</h3>
                  <div className="form-grid">
                    <label className="field">
                      Release Group Allowlist
                      <input value={rgAllow} onChange={(e) => setRgAllow(e.target.value)} />
                    </label>
                    <label className="field">
                      Release Group Blocklist
                      <input value={rgBlock} onChange={(e) => setRgBlock(e.target.value)} />
                    </label>
                    <label className="field">
                      Manual Aliases
                      <input value={aliases} onChange={(e) => setAliases(e.target.value)} />
                    </label>
                    <label className="row" style={{ marginTop: 18 }}>
                      <input
                        type="checkbox"
                        checked={locked}
                        onChange={(e) => setLocked(e.target.checked)}
                      />
                      Import-lock movie
                    </label>
                  </div>
                  <button
                    className="btn btn-primary btn-sm"
                    style={{ marginTop: 12 }}
                    onClick={() => saveOverrides('movie', detailMovie.movie.tmdb_id)}
                  >
                    Save Overrides
                  </button>
                </div>
              </>
            )}
          </div>
        </div>
      )}

      {/* Show Manage / Move / Season & Episode Search-Replace Modal */}
      {detailShow && (
        <div className="modal-backdrop" onClick={() => setDetailShow(null)}>
          <div className="modal" style={{ maxWidth: 940 }} onClick={(e) => e.stopPropagation()}>
            <div className="page-head" style={{ marginBottom: 12 }}>
              <div>
                <h2 style={{ margin: 0 }}>
                  {detailShow.show.title}{' '}
                  {detailShow.show.year ? `(${detailShow.show.year})` : ''}
                </h2>
                <div className="media-sub">
                  {detailShow.show.series_type} · {detailShow.show.numbering_source.toUpperCase()} ordering
                </div>
              </div>
              <button className="btn btn-sm" onClick={() => setDetailShow(null)}>
                Close
              </button>
            </div>

            {user.is_admin && (
              <>
                <div className="card">
                  <h3 style={{ marginTop: 0 }}>Move to Another Library (e.g. TV → Anime)</h3>
                  <div className="row">
                    <select
                      value={moveTargetLib}
                      onChange={(e) => setMoveTargetLib(e.target.value ? Number(e.target.value) : '')}
                    >
                      {libraries
                        .filter((l) => l.kind === 'show')
                        .map((l) => (
                          <option key={l.id} value={l.id}>
                            {l.name} ({l.series_type} · {l.root_path})
                          </option>
                        ))}
                    </select>
                    <label className="row" style={{ fontSize: '0.84rem' }}>
                      <input
                        type="checkbox"
                        checked={moveFilesOnDisk}
                        onChange={(e) => setMoveFilesOnDisk(e.target.checked)}
                      />
                      Also move &amp; rename episode files on disk
                    </label>
                    <button
                      className="btn btn-primary btn-sm"
                      disabled={moving || moveTargetLib === detailShow.show.library_id}
                      onClick={() => moveLibrary('show', detailShow.show.id)}
                    >
                      {moving ? 'Moving…' : 'Move Library'}
                    </button>
                  </div>
                </div>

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
                    <button
                      className="btn btn-primary btn-sm"
                      onClick={() => saveOverrides('show', detailShow.show.tmdb_id)}
                    >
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
              </>
            )}

            <h3>Seasons &amp; Episodes ({detailShow.episodes.length})</h3>
            {groupedSeasons.map(([seasonNum, eps]) => (
              <div className="card" key={seasonNum}>
                <div className="page-head" style={{ marginBottom: 10 }}>
                  <h4 style={{ margin: 0 }}>
                    {seasonNum === 0 ? 'Specials' : `Season ${seasonNum}`} ({eps.length} ep
                    {eps.length === 1 ? '' : 's'})
                  </h4>
                  {user.is_admin && detailShow.show.tmdb_id && seasonNum > 0 && (
                    <button
                      className="btn btn-sm btn-primary"
                      onClick={() =>
                        setSearchTarget({
                          scope: 'season',
                          tmdb_id: detailShow.show.tmdb_id!,
                          title: detailShow.show.title,
                          year: detailShow.show.year,
                          season_number: seasonNum,
                          target_library_id: detailShow.show.library_id ?? null,
                          forceReplace: true,
                        })
                      }
                    >
                      Search Season {seasonNum} Pack (Replace)
                    </button>
                  )}
                </div>
                <table>
                  <thead>
                    <tr>
                      <th>Ep</th>
                      <th>Abs</th>
                      <th>Title</th>
                      <th>Status</th>
                      {user.is_admin && detailShow.show.tmdb_id && <th>Actions</th>}
                    </tr>
                  </thead>
                  <tbody>
                    {eps.map((ep) => (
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
                        {user.is_admin && detailShow.show.tmdb_id && (
                          <td>
                            <button
                              className="btn btn-sm"
                              onClick={() =>
                                setSearchTarget({
                                  scope: 'episode',
                                  tmdb_id: detailShow.show.tmdb_id!,
                                  title: detailShow.show.title,
                                  year: detailShow.show.year,
                                  season_number: ep.season_number,
                                  episode_number: ep.episode_number,
                                  target_library_id: detailShow.show.library_id ?? null,
                                  forceReplace: Boolean(ep.has_file),
                                })
                              }
                            >
                              {ep.has_file ? 'Replace' : 'Search'}
                            </button>
                          </td>
                        )}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ))}
          </div>
        </div>
      )}

      <ReleaseSearchModal
        target={searchTarget}
        onClose={() => setSearchTarget(null)}
        notify={notify}
      />
    </div>
  );
}
