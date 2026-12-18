import { useEffect, useState } from 'react';
import { api, fmtBytes, type User } from '../api';

interface WishRow {
  id: number;
  kind: 'movie' | 'episode';
  title: string;
  year?: number | null;
  season_number?: number | null;
  episode_number?: number | null;
  air_date?: string | null;
  is_upcoming?: boolean;
  target_library_name?: string | null;
  status: string;
  note: string;
}

interface DownloadRow {
  id: number;
  kind: string;
  release_title: string;
  indexer_name: string;
  info_url: string;
  status: string;
  progress: number;
  size_bytes: number;
  quality_label: string;
  matched_title?: string;
  matched_season?: number | null;
  matched_season_range?: [number, number] | null;
  is_series_pack?: boolean;
  matched_episode?: number | null;
  source?: string;
  dest_path?: string;
  error: string;
}

interface JobRun {
  id: number;
  job_name: string;
  status: string;
  summary: string;
  started_at: string;
}

interface Props {
  user: User;
  eventTick: number;
  notify: (msg: string) => void;
}

export default function ActivityPage({ user, eventTick, notify }: Props) {
  const [wishlist, setWishlist] = useState<WishRow[]>([]);
  const [downloads, setDownloads] = useState<DownloadRow[]>([]);
  const [runs, setRuns] = useState<JobRun[]>([]);

  const load = async () => {
    const [w, d] = await Promise.all([
      api<{ items: WishRow[] }>('/api/wishlist'),
      api<{ downloads: DownloadRow[] }>('/api/downloads'),
    ]);
    setWishlist(w.items);
    setDownloads(d.downloads);
    if (user.is_admin) {
      const r = await api<{ runs: JobRun[] }>('/api/jobs/runs');
      setRuns(r.runs);
    }
  };

  useEffect(() => {
    void load();
  }, [eventTick]);

  const runJob = async (name: string) => {
    try {
      const res = await api<Record<string, unknown>>(`/api/jobs/${name}/run`, { method: 'POST' });
      notify(`${name}: ${JSON.stringify(res)}`);
      await load();
    } catch (err) {
      notify((err as Error).message);
    }
  };

  const removeWish = async (id: number) => {
    await api(`/api/wishlist/${id}`, { method: 'DELETE' });
    await load();
  };

  const cancelDl = async (id: number) => {
    await api(`/api/downloads/${id}`, { method: 'DELETE' });
    notify('Removed download');
    await load();
  };

  const retryDl = async (id: number) => {
    try {
      await api(`/api/downloads/${id}/retry`, { method: 'POST' });
      notify('Retrying import…');
      await load();
    } catch (err) {
      notify((err as Error).message);
    }
  };

  return (
    <div>
      <div className="page-head">
        <h1>Wishlist &amp; Activity</h1>
        {user.is_admin && (
          <div className="row">
            <button className="btn btn-primary btn-sm" onClick={() => runJob('wishlist_drain')}>
              Search Wishlist Now
            </button>
            <button className="btn btn-sm" onClick={() => runJob('show_monitor')}>
              Check New Episodes
            </button>
            <button className="btn btn-sm" onClick={() => runJob('rss_sync')}>
              Run RSS Sync
            </button>
            <button className="btn btn-sm" onClick={() => runJob('plex_sync')}>
              Sync Plex
            </button>
          </div>
        )}
      </div>

      <div className="card">
        <h2 style={{ marginTop: 0 }}>Downloads ({downloads.length})</h2>
        {downloads.length === 0 ? (
          <p style={{ color: 'var(--muted)', margin: 0 }}>No downloads yet.</p>
        ) : (
          <table>
            <thead>
              <tr>
                <th>Release</th>
                <th>Quality</th>
                <th>Progress</th>
                <th>Size</th>
                <th>Status</th>
                {user.is_admin && <th />}
              </tr>
            </thead>
            <tbody>
              {downloads.map((d) => (
                <tr key={d.id}>
                  <td>
                    {d.info_url ? (
                      <a href={d.info_url} target="_blank" rel="noreferrer">
                        {d.release_title}
                      </a>
                    ) : (
                      d.release_title
                    )}
                    <div className="media-sub">
                      {d.matched_title && (
                        <>
                          Matched:{' '}
                          <strong>
                            {d.matched_title}
                            {d.kind === 'episode' &&
                            d.matched_season != null &&
                            d.matched_episode != null
                              ? ` S${String(d.matched_season).padStart(2, '0')}E${String(d.matched_episode).padStart(2, '0')}`
                              : d.kind === 'season'
                                ? d.matched_season_range && d.matched_season_range.length === 2
                                  ? ` S${String(d.matched_season_range[0]).padStart(2, '0')}-S${String(d.matched_season_range[1]).padStart(2, '0')}`
                                  : d.is_series_pack || d.matched_season == null
                                    ? ' Complete Series'
                                    : ` S${String(d.matched_season).padStart(2, '0')}`
                                : ''}
                          </strong>
                          {' · '}
                        </>
                      )}
                      {d.source ? `via ${d.source} · ` : ''}
                      {d.indexer_name || d.kind}
                      {d.error ? ` · ${d.error}` : ''}
                    </div>
                  </td>
                  <td>{d.quality_label || '—'}</td>
                  <td>
                    <div className="progress">
                      <div style={{ width: `${Math.min(100, Math.max(0, d.progress))}%` }} />
                    </div>
                  </td>
                  <td>{fmtBytes(d.size_bytes)}</td>
                  <td>
                    <span
                      className={`badge ${
                        d.status === 'completed' || d.status === 'seeding'
                          ? 'badge-ok'
                          : d.status === 'failed'
                            ? 'badge-err'
                            : 'badge-blue'
                      }`}
                    >
                      {d.status}
                    </span>
                  </td>
                  {user.is_admin && (
                    <td>
                      <div className="row">
                        {(d.status === 'failed' || d.status === 'importing') && (
                          <button className="btn btn-sm" onClick={() => retryDl(d.id)}>
                            Retry Import
                          </button>
                        )}
                        <button className="btn btn-danger btn-sm" onClick={() => cancelDl(d.id)}>
                          Remove
                        </button>
                      </div>
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      <div className="card">
        <h2 style={{ marginTop: 0 }}>Wishlist ({wishlist.length})</h2>
        {wishlist.length === 0 ? (
          <p style={{ color: 'var(--muted)', margin: 0 }}>Wishlist is empty.</p>
        ) : (
          <table>
            <thead>
              <tr>
                <th>Title</th>
                <th>Library</th>
                <th>Status</th>
                <th>Note</th>
                {user.is_admin && <th />}
              </tr>
            </thead>
            <tbody>
              {wishlist.map((w) => (
                <tr key={w.id}>
                  <td>
                    <strong>{w.title}</strong>{' '}
                    {w.kind === 'episode' && w.season_number != null && w.episode_number != null
                      ? `S${String(w.season_number).padStart(2, '0')}E${String(w.episode_number).padStart(2, '0')}`
                      : w.year
                        ? `(${w.year})`
                        : ''}
                  </td>
                  <td>{w.target_library_name || 'Default'}</td>
                  <td>
                    {w.is_upcoming ? (
                      <span className="badge">Upcoming ({w.air_date})</span>
                    ) : (
                      <span className={`badge ${w.status === 'held' ? 'badge-warn' : 'badge-blue'}`}>
                        {w.status}
                      </span>
                    )}
                  </td>
                  <td className="media-sub">{w.note || '—'}</td>
                  {user.is_admin && (
                    <td>
                      <button className="btn btn-danger btn-sm" onClick={() => removeWish(w.id)}>
                        Remove
                      </button>
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {user.is_admin && runs.length > 0 && (
        <div className="card">
          <h2 style={{ marginTop: 0 }}>Recent Job Runs</h2>
          <table>
            <thead>
              <tr>
                <th>Job</th>
                <th>Status</th>
                <th>Summary</th>
                <th>Started</th>
              </tr>
            </thead>
            <tbody>
              {runs.slice(0, 10).map((r) => (
                <tr key={r.id}>
                  <td>{r.job_name}</td>
                  <td>
                    <span className={`badge ${r.status === 'failed' ? 'badge-err' : 'badge-ok'}`}>
                      {r.status}
                    </span>
                  </td>
                  <td className="media-sub">{r.summary || '—'}</td>
                  <td className="media-sub">{r.started_at}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
