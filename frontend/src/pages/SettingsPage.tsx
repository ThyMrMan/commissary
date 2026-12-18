import { useEffect, useState } from 'react';
import { api, type Library, type User } from '../api';

interface Props {
  libraries: Library[];
  onLibrariesChanged: () => Promise<void>;
  notify: (msg: string) => void;
}

export default function SettingsPage({ libraries, onLibrariesChanged, notify }: Props) {
  const [settings, setSettings] = useState<Record<string, unknown>>({});
  const [users, setUsers] = useState<User[]>([]);
  const [plexSections, setPlexSections] = useState<
    Array<{ key: string; title: string; kind: string; locations: string[] }>
  >([]);
  const [migratePath, setMigratePath] = useState('');
  const [replaceDefaults, setReplaceDefaults] = useState(false);

  // New library form
  const [libName, setLibName] = useState('');
  const [libKind, setLibKind] = useState<'movie' | 'show'>('movie');
  const [libSeriesType, setLibSeriesType] = useState<'standard' | 'anime'>('standard');
  const [libRoot, setLibRoot] = useState('');
  const [libCat, setLibCat] = useState('');
  const [libPlexKey, setLibPlexKey] = useState('');

  const load = async () => {
    const [s, u] = await Promise.all([
      api<{ settings: Record<string, unknown> }>('/api/settings'),
      api<{ users: User[] }>('/api/auth/users'),
    ]);
    setSettings(s.settings);
    setUsers(u.users);
    try {
      const sec = await api<{
        sections: Array<{ key: string; title: string; kind: string; locations: string[] }>;
      }>('/api/settings/plex/sections');
      setPlexSections(sec.sections);
    } catch {
      // Plex not configured yet
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const setVal = (key: string, value: unknown) =>
    setSettings((cur) => ({ ...cur, [key]: value }));

  const saveSettings = async () => {
    const payload: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(settings)) {
      payload[k] = v === '__SET__' ? '__UNCHANGED__' : v;
    }
    const res = await api<{ settings: Record<string, unknown> }>('/api/settings', {
      method: 'PUT',
      body: JSON.stringify(payload),
    });
    setSettings(res.settings);
    notify('Settings saved');
  };

  const testService = async (svc: string) => {
    await saveSettings();
    const res = await api<{ ok: boolean; message: string }>(`/api/settings/test/${svc}`, {
      method: 'POST',
    });
    notify(`${svc}: ${res.message}`);
    if (svc === 'plex' && res.ok) {
      await load();
    }
  };

  const addLibrary = async () => {
    if (!libName.trim()) return;
    await api('/api/libraries', {
      method: 'POST',
      body: JSON.stringify({
        name: libName,
        kind: libKind,
        series_type: libSeriesType,
        root_path: libRoot,
        qbit_category: libCat,
        plex_section_key: libPlexKey,
      }),
    });
    setLibName('');
    setLibRoot('');
    setLibCat('');
    await onLibrariesChanged();
    notify('Library added');
  };

  const deleteLibrary = async (id: number) => {
    await api(`/api/libraries/${id}`, { method: 'DELETE' });
    await onLibrariesChanged();
    notify('Library deleted');
  };

  const toggleAutoApprove = async (u: User) => {
    await api(`/api/auth/users/${u.id}`, {
      method: 'PATCH',
      body: JSON.stringify({ auto_approve: !u.auto_approve }),
    });
    await load();
  };

  const runMigratePath = async () => {
    if (!migratePath.trim()) return;
    try {
      const res = await api<{ imported: Record<string, number> }>('/api/settings/migrate-soulsync', {
        method: 'POST',
        body: JSON.stringify({ source_db_path: migratePath.trim(), replace_defaults: replaceDefaults }),
      });
      await onLibrariesChanged();
      await load();
      notify(`Imported: ${JSON.stringify(res.imported)}`);
    } catch (err) {
      notify((err as Error).message);
    }
  };

  const runMigrateUpload = async (file: File | undefined) => {
    if (!file) return;
    const fd = new FormData();
    fd.append('file', file);
    try {
      const res = await api<{ imported: Record<string, number> }>(
        `/api/settings/migrate-soulsync/upload?replace_defaults=${replaceDefaults}`,
        { method: 'POST', body: fd },
      );
      await onLibrariesChanged();
      await load();
      notify(`Imported: ${JSON.stringify(res.imported)}`);
    } catch (err) {
      notify((err as Error).message);
    }
  };

  return (
    <div>
      <div className="page-head">
        <h1>Settings</h1>
        <button className="btn btn-primary" onClick={saveSettings}>
          Save Settings
        </button>
      </div>

      <div className="card">
        <h2 style={{ marginTop: 0 }}>Connections</h2>
        <div className="form-grid">
          <label className="field">
            TMDB API Key
            <input
              type="password"
              value={String(settings['tmdb.api_key'] || '')}
              onChange={(e) => setVal('tmdb.api_key', e.target.value)}
            />
          </label>
          <label className="field">
            TVDB v4 API Key (for anime / TVDB ordering)
            <input
              type="password"
              value={String(settings['tvdb.api_key'] || '')}
              onChange={(e) => setVal('tvdb.api_key', e.target.value)}
            />
          </label>
          <label className="field">
            Prowlarr URL
            <input
              placeholder="http://prowlarr:9696"
              value={String(settings['prowlarr.url'] || '')}
              onChange={(e) => setVal('prowlarr.url', e.target.value)}
            />
          </label>
          <label className="field">
            Prowlarr API Key
            <input
              type="password"
              value={String(settings['prowlarr.api_key'] || '')}
              onChange={(e) => setVal('prowlarr.api_key', e.target.value)}
            />
          </label>
          <label className="field">
            qBittorrent URL
            <input
              placeholder="http://qbittorrent:8080"
              value={String(settings['qbittorrent.url'] || '')}
              onChange={(e) => setVal('qbittorrent.url', e.target.value)}
            />
          </label>
          <label className="field">
            qBittorrent Username
            <input
              value={String(settings['qbittorrent.username'] || '')}
              onChange={(e) => setVal('qbittorrent.username', e.target.value)}
            />
          </label>
          <label className="field">
            qBittorrent Password
            <input
              type="password"
              value={String(settings['qbittorrent.password'] || '')}
              onChange={(e) => setVal('qbittorrent.password', e.target.value)}
            />
          </label>
          <label className="field">
            Plex Server URL
            <input
              placeholder="http://plex:32400"
              value={String(settings['plex.url'] || '')}
              onChange={(e) => setVal('plex.url', e.target.value)}
            />
          </label>
          <label className="field">
            Plex Token
            <input
              type="password"
              value={String(settings['plex.token'] || '')}
              onChange={(e) => setVal('plex.token', e.target.value)}
            />
          </label>
        </div>
        <div className="row" style={{ marginTop: 12 }}>
          {['tmdb', 'tvdb', 'prowlarr', 'qbittorrent', 'plex'].map((svc) => (
            <button key={svc} className="btn btn-sm" onClick={() => testService(svc)}>
              Test {svc.toUpperCase()}
            </button>
          ))}
        </div>
      </div>

      <div className="card">
        <h2 style={{ marginTop: 0 }}>Automation, Import &amp; Seeding</h2>
        <div className="form-grid">
          <label className="field">
            Import Mode
            <select
              value={String(settings['import.mode'] || 'hardlink')}
              onChange={(e) => setVal('import.mode', e.target.value)}
            >
              <option value="hardlink">Hardlink (recommended for seeding)</option>
              <option value="move">Move</option>
              <option value="copy">Copy</option>
            </select>
          </label>
          <label className="field">
            Seed Ratio Goal (0 = keep seeding)
            <input
              type="number"
              step="0.1"
              value={String(settings['qbittorrent.seed_ratio_goal'] ?? 0)}
              onChange={(e) => setVal('qbittorrent.seed_ratio_goal', Number(e.target.value))}
            />
          </label>
          <label className="field">
            Seed Hours Goal (0 = disabled)
            <input
              type="number"
              value={String(settings['qbittorrent.seed_time_goal_hours'] ?? 0)}
              onChange={(e) => setVal('qbittorrent.seed_time_goal_hours', Number(e.target.value))}
            />
          </label>
          <label className="field">
            RSS Sync Interval (min, 0 = off)
            <input
              type="number"
              value={String(settings['schedule.rss_interval_minutes'] ?? 15)}
              onChange={(e) => setVal('schedule.rss_interval_minutes', Number(e.target.value))}
            />
          </label>
          <label className="field">
            Wishlist Drain Interval (min, 0 = off)
            <input
              type="number"
              value={String(settings['schedule.wishlist_interval_minutes'] ?? 30)}
              onChange={(e) => setVal('schedule.wishlist_interval_minutes', Number(e.target.value))}
            />
          </label>
          <label className="field">
            Plex Sync Interval (min, 0 = off)
            <input
              type="number"
              value={String(settings['schedule.plex_sync_interval_minutes'] ?? 360)}
              onChange={(e) => setVal('schedule.plex_sync_interval_minutes', Number(e.target.value))}
            />
          </label>
        </div>
      </div>

      <div className="card">
        <h2 style={{ marginTop: 0 }}>Libraries</h2>
        <table>
          <thead>
            <tr>
              <th>Name</th>
              <th>Kind</th>
              <th>Root Path</th>
              <th>qBit Category</th>
              <th>Plex Section</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {libraries.map((l) => (
              <tr key={l.id}>
                <td>
                  <strong>{l.name}</strong>
                </td>
                <td>
                  {l.kind} ({l.series_type})
                </td>
                <td>
                  <code>{l.root_path}</code>
                </td>
                <td>{l.qbit_category || '—'}</td>
                <td>{l.plex_section_key || '—'}</td>
                <td>
                  <button className="btn btn-danger btn-sm" onClick={() => deleteLibrary(l.id)}>
                    Delete
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className="form-grid" style={{ marginTop: 14 }}>
          <input placeholder="Library name (e.g. 4K Movies)" value={libName} onChange={(e) => setLibName(e.target.value)} />
          <select value={libKind} onChange={(e) => setLibKind(e.target.value as 'movie' | 'show')}>
            <option value="movie">Movie</option>
            <option value="show">TV / Anime</option>
          </select>
          <select value={libSeriesType} onChange={(e) => setLibSeriesType(e.target.value as 'standard' | 'anime')}>
            <option value="standard">Standard</option>
            <option value="anime">Anime</option>
          </select>
          <input placeholder="Root path (/media/movies-4k)" value={libRoot} onChange={(e) => setLibRoot(e.target.value)} />
          <input placeholder="qBit category" value={libCat} onChange={(e) => setLibCat(e.target.value)} />
          {plexSections.length > 0 ? (
            <select value={libPlexKey} onChange={(e) => setLibPlexKey(e.target.value)}>
              <option value="">Plex Section (optional)</option>
              {plexSections.map((s) => (
                <option key={s.key} value={s.key}>
                  {s.title} (#{s.key})
                </option>
              ))}
            </select>
          ) : (
            <input placeholder="Plex section key" value={libPlexKey} onChange={(e) => setLibPlexKey(e.target.value)} />
          )}
        </div>
        <button className="btn btn-primary btn-sm" style={{ marginTop: 10 }} onClick={addLibrary}>
          Add Library
        </button>
      </div>

      <div className="card">
        <h2 style={{ marginTop: 0 }}>One-Shot SoulSync Migration</h2>
        <p className="media-sub" style={{ marginTop: -4 }}>
          Import your existing libraries, quality profiles, per-title overrides, and active movie/episode wishlist from a SoulSync / Commissary <code>video_library.db</code>.
        </p>
        <div className="row">
          <input
            style={{ width: 320 }}
            placeholder="/data/video_library.db (path inside container)"
            value={migratePath}
            onChange={(e) => setMigratePath(e.target.value)}
          />
          <button className="btn btn-primary btn-sm" onClick={runMigratePath}>
            Import From Path
          </button>
          <label className="btn btn-sm">
            Upload video_library.db
            <input
              type="file"
              accept=".db,.sqlite,.sqlite3"
              style={{ display: 'none' }}
              onChange={(e) => void runMigrateUpload(e.target.files?.[0])}
            />
          </label>
          <label className="row" style={{ fontSize: '0.82rem' }}>
            <input
              type="checkbox"
              checked={replaceDefaults}
              onChange={(e) => setReplaceDefaults(e.target.checked)}
            />
            Replace default libraries
          </label>
        </div>
      </div>

      <div className="card">
        <h2 style={{ marginTop: 0 }}>Users</h2>
        <table>
          <thead>
            <tr>
              <th>Username</th>
              <th>Role</th>
              <th>Auto-Approve Requests</th>
            </tr>
          </thead>
          <tbody>
            {users.map((u) => (
              <tr key={u.id}>
                <td>
                  <strong>{u.username}</strong> {u.plex_username ? `(${u.plex_username})` : ''}
                </td>
                <td>
                  <span className="badge">{u.role}</span>
                </td>
                <td>
                  <button className="btn btn-sm" onClick={() => toggleAutoApprove(u)}>
                    {u.auto_approve ? 'Enabled' : 'Disabled'}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
