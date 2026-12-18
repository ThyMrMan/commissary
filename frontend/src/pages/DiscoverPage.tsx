import { type FormEvent, useEffect, useState } from 'react';
import { api, fmtBytes, type Library, type User } from '../api';

interface Card {
  kind: 'movie' | 'show';
  tmdb_id: number;
  title: string;
  year?: number | null;
  poster_url?: string | null;
  overview?: string;
  owned?: boolean;
  request_status?: string | null;
  in_wishlist?: boolean;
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
  user: User;
  libraries: Library[];
  notify: (msg: string) => void;
}

export default function DiscoverPage({ user, libraries, notify }: Props) {
  const [query, setQuery] = useState('');
  const [items, setItems] = useState<Card[]>([]);
  const [tmdbConfigured, setTmdbConfigured] = useState(true);
  const [busy, setBusy] = useState(false);

  // Request modal state
  const [selected, setSelected] = useState<Card | null>(null);
  const [targetLibId, setTargetLibId] = useState<number | ''>('');
  const [seasonsText, setSeasonsText] = useState('');
  const [note, setNote] = useState('');

  // Manual Prowlarr search modal state
  const [searchTitle, setSearchTitle] = useState<Card | null>(null);
  const [candidates, setCandidates] = useState<Candidate[]>([]);
  const [searchCtx, setSearchCtx] = useState<Record<string, unknown>>({});
  const [searchingProwlarr, setSearchingProwlarr] = useState(false);

  const loadTrending = async () => {
    setBusy(true);
    try {
      const res = await api<{ items: Card[]; tmdb_configured: boolean }>('/api/discover/trending');
      setItems(res.items);
      setTmdbConfigured(res.tmdb_configured);
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    void loadTrending();
  }, []);

  const doSearch = async (e: FormEvent) => {
    e.preventDefault();
    if (!query.trim()) {
      await loadTrending();
      return;
    }
    setBusy(true);
    try {
      const res = await api<{ items: Card[] }>(
        `/api/discover/search?q=${encodeURIComponent(query.trim())}`,
      );
      setItems(res.items);
    } catch (err) {
      notify((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const openRequest = (card: Card) => {
    setSelected(card);
    const matchLibs = libraries.filter((l) => l.kind === card.kind);
    const def = matchLibs.find((l) => l.is_default) || matchLibs[0];
    setTargetLibId(def ? def.id : '');
    setSeasonsText('');
    setNote('');
  };

  const submitRequest = async () => {
    if (!selected) return;
    const seasons = seasonsText
      .split(',')
      .map((s) => Number.parseInt(s.trim(), 10))
      .filter((n) => Number.isFinite(n) && n > 0);
    try {
      const res = await api<{ status: string; wishlist_added: number }>('/api/requests', {
        method: 'POST',
        body: JSON.stringify({
          kind: selected.kind,
          tmdb_id: selected.tmdb_id,
          title: selected.title,
          year: selected.year,
          poster_url: selected.poster_url,
          target_library_id: targetLibId === '' ? null : Number(targetLibId),
          seasons,
          note,
        }),
      });
      notify(
        res.status === 'approved'
          ? `Approved & added ${selected.title} to wishlist`
          : `Requested ${selected.title} (pending approval)`,
      );
      setSelected(null);
      await loadTrending();
    } catch (err) {
      notify((err as Error).message);
    }
  };

  const openManualSearch = async (card: Card) => {
    setSearchTitle(card);
    setCandidates([]);
    setSearchingProwlarr(true);
    try {
      const res = await api<{ candidates: Candidate[]; context: Record<string, unknown> }>(
        '/api/search/manual',
        {
          method: 'POST',
          body: JSON.stringify({
            kind: card.kind === 'movie' ? 'movie' : 'season',
            tmdb_id: card.tmdb_id,
            title: card.title,
            year: card.year,
            season_number: card.kind === 'show' ? 1 : null,
          }),
        },
      );
      setCandidates(res.candidates);
      setSearchCtx(res.context);
    } catch (err) {
      notify((err as Error).message);
    } finally {
      setSearchingProwlarr(false);
    }
  };

  const grabCandidate = async (cand: Candidate) => {
    if (!searchTitle) return;
    try {
      await api('/api/downloads/grab', {
        method: 'POST',
        body: JSON.stringify({
          scope: searchTitle.kind === 'movie' ? 'movie' : 'season',
          candidate: cand,
          context: searchCtx,
        }),
      });
      notify(`Sent to qBittorrent: ${cand.title}`);
      setSearchTitle(null);
    } catch (err) {
      notify((err as Error).message);
    }
  };

  return (
    <div>
      <div className="page-head">
        <h1>Discover &amp; Search</h1>
        <form className="row" onSubmit={doSearch}>
          <input
            style={{ width: 280 }}
            placeholder="Search movies, TV shows, anime…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          <button className="btn btn-primary" type="submit" disabled={busy}>
            Search
          </button>
        </form>
      </div>

      {!tmdbConfigured && (
        <div className="card" style={{ borderColor: 'var(--warn)' }}>
          Add your <strong>TMDB API key</strong> in <strong>Settings</strong> to enable discovery &amp; search.
        </div>
      )}

      <div className="grid">
        {items.map((item) => (
          <div className="media-card" key={`${item.kind}-${item.tmdb_id}`}>
            {item.poster_url ? (
              <img className="poster" src={item.poster_url} alt={item.title} loading="lazy" />
            ) : (
              <div className="poster-empty">No poster</div>
            )}
            <div className="media-body">
              <div className="media-title">{item.title}</div>
              <div className="media-sub">
                {item.kind === 'movie' ? 'Movie' : 'TV / Anime'} {item.year ? `· ${item.year}` : ''}
              </div>
              <div className="row" style={{ gap: 4 }}>
                {item.owned && <span className="badge badge-ok">Owned</span>}
                {item.in_wishlist && <span className="badge badge-blue">Wanted</span>}
                {item.request_status === 'pending' && <span className="badge badge-warn">Pending</span>}
              </div>
              <div className="row" style={{ marginTop: 'auto', paddingTop: 6 }}>
                <button className="btn btn-primary btn-sm" onClick={() => openRequest(item)}>
                  {user.is_admin ? 'Add / Request' : 'Request'}
                </button>
                {user.is_admin && (
                  <button className="btn btn-sm" onClick={() => openManualSearch(item)}>
                    Releases
                  </button>
                )}
              </div>
            </div>
          </div>
        ))}
      </div>

      {selected && (
        <div className="modal-backdrop" onClick={() => setSelected(null)}>
          <div className="modal" onClick={(e) => e.stopPropagation()}>
            <h2 style={{ marginTop: 0 }}>
              {selected.title} {selected.year ? `(${selected.year})` : ''}
            </h2>
            <div className="col">
              <label className="field">
                Target Library
                <select
                  value={targetLibId}
                  onChange={(e) => setTargetLibId(e.target.value ? Number(e.target.value) : '')}
                >
                  {libraries
                    .filter((l) => l.kind === selected.kind)
                    .map((l) => (
                      <option key={l.id} value={l.id}>
                        {l.name} ({l.series_type})
                      </option>
                    ))}
                </select>
              </label>
              {selected.kind === 'show' && (
                <label className="field">
                  Seasons (comma-separated, leave blank for all seasons)
                  <input
                    placeholder="e.g. 1, 2"
                    value={seasonsText}
                    onChange={(e) => setSeasonsText(e.target.value)}
                  />
                </label>
              )}
              <label className="field">
                Note (optional)
                <input value={note} onChange={(e) => setNote(e.target.value)} />
              </label>
              <div className="row">
                <button className="btn btn-primary" onClick={submitRequest}>
                  {user.is_admin ? 'Approve & Add to Wishlist' : 'Submit Request'}
                </button>
                <button className="btn" onClick={() => setSelected(null)}>
                  Cancel
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {searchTitle && (
        <div className="modal-backdrop" onClick={() => setSearchTitle(null)}>
          <div className="modal" onClick={(e) => e.stopPropagation()}>
            <div className="page-head" style={{ marginBottom: 12 }}>
              <h2 style={{ margin: 0 }}>Releases: {searchTitle.title}</h2>
              <button className="btn btn-sm" onClick={() => setSearchTitle(null)}>
                Close
              </button>
            </div>
            {searchingProwlarr ? (
              <p style={{ color: 'var(--muted)' }}>Searching Prowlarr…</p>
            ) : candidates.length === 0 ? (
              <p style={{ color: 'var(--muted)' }}>No torrent results found.</p>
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
                        <button className="btn btn-sm btn-primary" onClick={() => grabCandidate(c)}>
                          Grab
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
