import { useEffect, useState } from 'react';
import { api, type Library, type User } from '../api';
import ReleaseSearchModal, { type ReleaseSearchTarget } from '../components/ReleaseSearchModal';

interface MediaRequest {
  id: number;
  user_id: number;
  kind: 'movie' | 'show';
  tmdb_id: number;
  title: string;
  year?: number | null;
  status: 'pending' | 'approved' | 'denied' | 'available';
  requested_by: string;
  target_library_id?: number | null;
  target_library_name?: string | null;
  seasons: number[];
  wishlist_seasons?: number[];
  note: string;
  admin_note: string;
  created_at: string;
}

interface Props {
  user: User;
  libraries: Library[];
  eventTick: number;
  notify: (msg: string) => void;
}

export default function RequestsPage({ user, libraries, eventTick, notify }: Props) {
  const [rows, setRows] = useState<MediaRequest[]>([]);
  const [libChoice, setLibChoice] = useState<Record<number, number>>({});
  const [searchTarget, setSearchTarget] = useState<ReleaseSearchTarget | null>(null);

  const load = async () => {
    const res = await api<{ requests: MediaRequest[] }>('/api/requests');
    setRows(res.requests);
  };

  useEffect(() => {
    void load();
  }, [eventTick]);

  const approve = async (r: MediaRequest) => {
    const chosen = libChoice[r.id] ?? r.target_library_id ?? null;
    try {
      const res = await api<{ wishlist_added: number }>(`/api/requests/${r.id}/approve`, {
        method: 'POST',
        body: JSON.stringify({ target_library_id: chosen }),
      });
      notify(`Approved ${r.title} (${res.wishlist_added} item(s) added to wishlist)`);
      await load();
    } catch (err) {
      notify((err as Error).message);
    }
  };

  const deny = async (r: MediaRequest) => {
    await api(`/api/requests/${r.id}/deny`, {
      method: 'POST',
      body: JSON.stringify({ admin_note: 'Denied by admin' }),
    });
    notify(`Denied ${r.title}`);
    await load();
  };

  const remove = async (r: MediaRequest) => {
    await api(`/api/requests/${r.id}`, { method: 'DELETE' });
    notify(`Removed request for ${r.title}`);
    await load();
  };

  const badgeClass = (s: string) =>
    s === 'available'
      ? 'badge-ok'
      : s === 'approved'
        ? 'badge-blue'
        : s === 'denied'
          ? 'badge-err'
          : 'badge-warn';

  return (
    <div>
      <div className="page-head">
        <h1>Requests</h1>
        <button className="btn btn-sm" onClick={load}>
          Refresh
        </button>
      </div>
      <div className="card">
        {rows.length === 0 ? (
          <p style={{ color: 'var(--muted)', margin: 0 }}>No requests yet.</p>
        ) : (
          <table>
            <thead>
              <tr>
                <th>Title</th>
                <th>Requested By</th>
                <th>Library</th>
                <th>Status</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.id}>
                  <td>
                    <strong>{r.title}</strong> {r.year ? `(${r.year})` : ''}
                    <div className="media-sub">
                      {r.kind}
                      {r.seasons.length > 0
                        ? ` · Seasons ${r.seasons.join(', ')}`
                        : r.kind === 'show' && r.wishlist_seasons && r.wishlist_seasons.length > 0
                          ? ` · All Seasons (${r.wishlist_seasons.map((s) => `S${s}`).join(', ')})`
                          : ''}
                      {r.note ? ` · "${r.note}"` : ''}
                    </div>
                  </td>
                  <td>{r.requested_by}</td>
                  <td>
                    {user.is_admin && r.status === 'pending' ? (
                      <select
                        value={libChoice[r.id] ?? r.target_library_id ?? ''}
                        onChange={(e) =>
                          setLibChoice((m) => ({ ...m, [r.id]: Number(e.target.value) }))
                        }
                      >
                        <option value="">Default</option>
                        {libraries
                          .filter((l) => l.kind === r.kind)
                          .map((l) => (
                            <option key={l.id} value={l.id}>
                              {l.name}
                            </option>
                          ))}
                      </select>
                    ) : (
                      r.target_library_name || 'Default'
                    )}
                  </td>
                  <td>
                    <span className={`badge ${badgeClass(r.status)}`}>{r.status}</span>
                  </td>
                  <td>
                    <div className="row">
                      {user.is_admin && r.status === 'pending' && (
                        <>
                          <button className="btn btn-primary btn-sm" onClick={() => approve(r)}>
                            Approve
                          </button>
                          <button className="btn btn-danger btn-sm" onClick={() => deny(r)}>
                            Deny
                          </button>
                        </>
                      )}
                      {user.is_admin && r.status === 'approved' && (
                        <button
                          className="btn btn-sm"
                          onClick={() => {
                            const reqSeasons =
                              r.seasons.length > 0 ? r.seasons : (r.wishlist_seasons || []);
                            setSearchTarget({
                              scope: r.kind === 'movie' ? 'movie' : 'season',
                              tmdb_id: r.tmdb_id,
                              title: r.title,
                              year: r.year,
                              season_number:
                                r.kind === 'show'
                                  ? reqSeasons.length === 1
                                    ? reqSeasons[0]
                                    : null
                                  : null,
                              availableSeasons: r.kind === 'show' ? reqSeasons : undefined,
                              target_library_id: r.target_library_id ?? null,
                            });
                          }}
                        >
                          Search Releases
                        </button>
                      )}
                      {(user.is_admin || r.user_id === user.id) && (
                        <button className="btn btn-danger btn-sm" onClick={() => remove(r)}>
                          Remove
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      <ReleaseSearchModal
        target={searchTarget}
        onClose={() => setSearchTarget(null)}
        notify={notify}
      />
    </div>
  );
}
