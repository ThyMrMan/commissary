import { useEffect, useState } from 'react';
import { api, fmtBytes } from '../api';

export interface ReleaseSearchTarget {
  scope: 'movie' | 'season' | 'episode';
  tmdb_id: number;
  title: string;
  year?: number | null;
  season_number?: number | null;
  episode_number?: number | null;
  availableSeasons?: number[];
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
  parsed?: {
    season?: number | null;
    is_season_pack?: boolean;
    is_series_pack?: boolean;
  };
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
  const [grabbedUrls, setGrabbedUrls] = useState<Record<string, boolean>>({});
  const [seasonOverride, setSeasonOverride] = useState<{
    target: ReleaseSearchTarget;
    season: number | null;
  } | null>(null);
  const [seasonsList, setSeasonsList] = useState<number[]>([]);

  const activeSeason =
    target && seasonOverride && seasonOverride.target === target
      ? seasonOverride.season
      : (target?.season_number ?? null);

  const selectSeason = (season: number | null) => {
    if (!target) return;
    setSeasonOverride({ target, season });
  };

  // Load full show season list whenever a new target opens
  useEffect(() => {
    if (!target) return;
    setGrabbedUrls({});
    if (target.scope !== 'season') {
      setSeasonsList([]);
      return;
    }
    const seed = new Set<number>();
    for (const s of target.availableSeasons || []) {
      if (s > 0) seed.add(s);
    }
    if (target.season_number && target.season_number > 0) {
      seed.add(target.season_number);
    }
    setSeasonsList(Array.from(seed).sort((a, b) => a - b));

    let cancelled = false;
    void (async () => {
      try {
        const detail = await api<{ seasons?: Array<{ season_number: number }> }>(
          `/api/discover/show/${target.tmdb_id}`,
        );
        if (cancelled) return;
        const merged = new Set(seed);
        for (const s of detail.seasons || []) {
          if (s.season_number > 0) merged.add(s.season_number);
        }
        setSeasonsList(Array.from(merged).sort((a, b) => a - b));
      } catch {
        // TMDB may not be configured; fall back to seed list
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [target]);

  // Run manual Prowlarr search whenever target or activeSeason changes
  useEffect(() => {
    if (!target) return;
    let cancelled = false;
    setLoading(true);
    setError(null);
    setCandidates([]);
    const seasonToSearch = target.scope === 'season' ? activeSeason : (target.season_number ?? null);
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
              season_number: seasonToSearch,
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
  }, [target, activeSeason]);

  if (!target) return null;

  const stayOpenOnGrab = target.scope === 'season' && !target.forceReplace && seasonsList.length > 1;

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
      if (stayOpenOnGrab) {
        setGrabbedUrls((prev) => ({ ...prev, [cand.download_url]: true }));
      } else {
        onClose();
      }
    } catch (err) {
      notify((err as Error).message);
    } finally {
      setGrabbing(null);
    }
  };

  const label =
    target.scope === 'episode' && target.season_number != null && target.episode_number != null
      ? `${target.title} S${String(target.season_number).padStart(2, '0')}E${String(target.episode_number).padStart(2, '0')}`
      : target.scope === 'season'
        ? activeSeason != null
          ? `${target.title} — Season ${activeSeason} Pack`
          : `${target.title} — All Seasons / Complete Series`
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

        {target.scope === 'season' && (
          <div className="row" style={{ marginBottom: 12, gap: 6, flexWrap: 'wrap' }}>
            <button
              className={`btn btn-sm ${activeSeason === null ? 'btn-primary' : ''}`}
              onClick={() => selectSeason(null)}
            >
              All Seasons / Complete
            </button>
            {seasonsList.map((s) => (
              <button
                key={s}
                className={`btn btn-sm ${activeSeason === s ? 'btn-primary' : ''}`}
                onClick={() => selectSeason(s)}
              >
                Season {s}
              </button>
            ))}
          </div>
        )}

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
              {candidates.map((c, idx) => {
                const alreadyGrabbed = Boolean(grabbedUrls[c.download_url]);
                return (
                  <tr key={idx}>
                    <td>
                      {c.info_url ? (
                        <a href={c.info_url} target="_blank" rel="noreferrer">
                          {c.title}
                        </a>
                      ) : (
                        c.title
                      )}
                      <div className="media-sub">
                        {c.indexer}
                        {target.scope === 'season' && c.parsed?.is_series_pack && (
                          <>
                            {' · '}
                            <span className="badge badge-blue">Complete Series</span>
                          </>
                        )}
                        {target.scope === 'season' &&
                          !c.parsed?.is_series_pack &&
                          c.parsed?.season != null && (
                            <>
                              {' · '}
                              <span className="badge">
                                S{String(c.parsed.season).padStart(2, '0')}
                              </span>
                            </>
                          )}
                      </div>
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
                        className={`btn btn-sm ${alreadyGrabbed ? '' : 'btn-primary'}`}
                        disabled={grabbing === c.download_url || alreadyGrabbed}
                        onClick={() => grab(c)}
                      >
                        {alreadyGrabbed
                          ? 'Grabbed ✓'
                          : grabbing === c.download_url
                            ? 'Adding…'
                            : target.forceReplace
                              ? 'Grab & Replace'
                              : 'Grab'}
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
