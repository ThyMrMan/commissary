import { useEffect, useState } from 'react';
import { api, fmtBytes } from '../api';

export interface ReleaseSearchTarget {
  scope: 'movie' | 'season' | 'episode';
  tmdb_id: number;
  title: string;
  year?: number | null;
  season_number?: number | null;
  episode_number?: number | null;
  target_library_id?: number | null;
  forceReplace?: boolean;
}

interface Candidate {
  title: string;
  indexer: string;
  info_url: string;
  download_url: string;
  size_bytes: number;
  seeders: number;
  quality_label: string;
  accepted: boolean;
  rejection_reasons: string[];
}

interface Props {
  target: ReleaseSearchTarget | null;
  onClose: () => void;
  notify: (msg: string) => void;
}

export default function ReleaseSearchModal({ target, onClose, notify }: Props) {
  const [candidates, setCandidates] = useState<Candidate[]>([]);
  const [ctx, setCtx] = useState<Record<string, unknown>>({});
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [grabbing, setGrabbing] = useState<string | null>(null);

  useEffect(() => {
    if (!target) return;
    let cancelled = false;
    setLoading(true);
    setError(null);
    setCandidates([]);
    void (async () => {
      try {
        const res = await api<{ candidates: Candidate[]; context: Record<string, unknown> }>(
          '/api/search/manual',
          {
            method: 'POST',
            body: JSON.stringify({
              kind: target.scope,
              tmdb_id: target.tmdb_id,
              title: target.title,
              year: target.year ?? null,
              season_number: target.season_number ?? null,
              episode_number: target.episode_number ?? null,
              target_library_id: target.target_library_id ?? null,
            }),
          },
        );
        if (!cancelled) {
          setCandidates(res.candidates);
          setCtx(res.context);
        }
      } catch (err) {
        if (!cancelled) setError((err as Error).message);
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [target]);

  if (!target) return null;

  const grab = async (cand: Candidate) => {
    setGrabbing(cand.download_url);
    try {
      await api('/api/downloads/grab', {
        method: 'POST',
        body: JSON.stringify({
          scope: target.scope,
          candidate: cand,
          context: {
            ...ctx,
            force_replace: Boolean(target.forceReplace),
          },
        }),
      });
      notify(
        target.forceReplace
          ? `Grabbing replacement in qBittorrent: ${cand.title}`
          : `Sent to qBittorrent: ${cand.title}`,
      );
      onClose();
    } catch (err) {
      notify((err as Error).message);
    } finally {
      setGrabbing(null);
    }
  };

  const label =
    target.scope === 'episode' && target.season_number != null && target.episode_number != null
      ? `${target.title} S${String(target.season_number).padStart(2, '0')}E${String(target.episode_number).padStart(2, '0')}`
      : target.scope === 'season' && target.season_number != null
        ? `${target.title} — Season ${target.season_number} Pack`
        : `${target.title}${target.year ? ` (${target.year})` : ''}`;

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal" style={{ maxWidth: 920 }} onClick={(e) => e.stopPropagation()}>
        <div className="page-head" style={{ marginBottom: 12 }}>
          <div>
            <h2 style={{ margin: 0 }}>{label}</h2>
            {target.forceReplace && (
              <div className="media-sub">
                In-place replacement mode — grabbing a release will replace your current file once imported.
              </div>
            )}
          </div>
          <button className="btn btn-sm" onClick={onClose}>
            Close
          </button>
        </div>

        {loading ? (
          <p style={{ color: 'var(--muted)' }}>Searching Prowlarr…</p>
        ) : error ? (
          <p style={{ color: 'var(--danger)' }}>{error}</p>
        ) : candidates.length === 0 ? (
          <p style={{ color: 'var(--muted)' }}>No torrent results found on Prowlarr.</p>
        ) : (
          <table>
            <thead>
              <tr>
                <th>Release</th>
                <th>Quality</th>
                <th>Size</th>
                <th>Seeds</th>
                <th>Status</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {candidates.map((c, idx) => (
                <tr key={idx}>
                  <td>
                    {c.info_url ? (
                      <a href={c.info_url} target="_blank" rel="noreferrer">
                        {c.title}
                      </a>
                    ) : (
                      c.title
                    )}
                    <div className="media-sub">{c.indexer}</div>
                  </td>
                  <td>
                    <span className="badge badge-blue">{c.quality_label}</span>
                  </td>
                  <td>{fmtBytes(c.size_bytes)}</td>
                  <td>{c.seeders}</td>
                  <td>
                    {c.accepted ? (
                      <span className="badge badge-ok">Match</span>
                    ) : (
                      <span className="badge badge-err" title={c.rejection_reasons.join('; ')}>
                        {c.rejection_reasons[0] || 'Rejected'}
                      </span>
                    )}
                  </td>
                  <td>
                    <button
                      className="btn btn-sm btn-primary"
                      disabled={grabbing === c.download_url}
                      onClick={() => grab(c)}
                    >
                      {grabbing === c.download_url
                        ? 'Adding…'
                        : target.forceReplace
                          ? 'Grab & Replace'
                          : 'Grab'}
                    </button>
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
