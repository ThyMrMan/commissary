import { useEffect, useState } from 'react';
import { api, type Library, type User } from '../api';

interface Props {
  libraries: Library[];
  onLibrariesChanged: () => Promise<void>;
  notify: (msg: string) => void;
}

interface QualityProfile {
  id: number;
  name: string;
  kind: 'movie' | 'show';
}

interface LibraryDraft {
  id: number | null;
  name: string;
  kind: 'movie' | 'show';
  series_type: 'standard' | 'anime';
  root_path: string;
  plex_section_key: string;
  qbit_category: string;
  path_mapping_from: string;
  path_mapping_to: string;
  quality_profile_id: number | null;
  folder_template: string;
  naming_template: string;
  season_folder_template: string;
  colon_replacement: string;
  auto_search: boolean;
  allow_upgrades: boolean;
  is_default: boolean;
}

const EMPTY_DRAFT: LibraryDraft = {
  id: null,
  name: '',
  kind: 'movie',
  series_type: 'standard',
  root_path: '',
  plex_section_key: '',
  qbit_category: '',
  path_mapping_from: '',
  path_mapping_to: '',
  quality_profile_id: null,
  folder_template: '',
  naming_template: '',
  season_folder_template: 'Season {Season:00}',
  colon_replacement: 'smart',
  auto_search: true,
  allow_upgrades: true,
  is_default: false,
};

export default function SettingsPage({ libraries, onLibrariesChanged, notify }: Props) {
  const [settings, setSettings] = useState<Record<string, unknown>>({});
  const [users, setUsers] = useState<User[]>([]);
  const [profiles, setProfiles] = useState<QualityProfile[]>([]);
  const [plexSections, setPlexSections] = useState<
    Array<{ key: string; title: string; kind: string; locations: string[] }>
  >([]);
  const [migratePath, setMigratePath] = useState('');
  const [replaceDefaults, setReplaceDefaults] = useState(false);

  // Add / Edit library modal state
  const [libDraft, setLibDraft] = useState<LibraryDraft | null>(null);

  const load = async () => {
    const [s, u, p] = await Promise.all([
      api<{ settings: Record<string, unknown> }>('/api/settings'),
      api<{ users: User[] }>('/api/auth/users'),
      api<{ profiles: QualityProfile[] }>('/api/quality-profiles'),
    ]);
    setSettings(s.settings);
    setUsers(u.users);
    setProfiles(p.profiles);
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

  const openNewLibrary = () => setLibDraft({ ...EMPTY_DRAFT });

  const openEditLibrary = (l: Library) =>
    setLibDraft({
      id: l.id,
      name: l.name,
      kind: l.kind,
      series_type: l.series_type,
      root_path: l.root_path || '',
      plex_section_key: l.plex_section_key || '',
      qbit_category: l.qbit_category || '',
      path_mapping_from: l.path_mapping_from || '',
      path_mapping_to: l.path_mapping_to || '',
      quality_profile_id: l.quality_profile_id ?? null,
      folder_template: l.folder_template || '',
      naming_template: l.naming_template || '',
      season_folder_template: l.season_folder_template || 'Season {Season:00}',
      colon_replacement: l.colon_replacement || 'smart',
      auto_search: Boolean(l.auto_search),
      allow_upgrades: Boolean(l.allow_upgrades),
      is_default: Boolean(l.is_default),
    });

  const saveLibraryDraft = async () => {
    if (!libDraft) return;
    if (!libDraft.name.trim()) {
      notify('Library name is required');
      return;
    }
    if (!libDraft.plex_section_key.trim()) {
      notify('Plex section is required so Plex Sync can index this library');
      return;
    }
    const { id, ...body } = libDraft;
    try {
      if (id == null) {
        await api('/api/libraries', { method: 'POST', body: JSON.stringify(body) });
        notify('Library added');
      } else {
        await api(`/api/libraries/${id}`, { method: 'PUT', body: JSON.stringify(body) });
        notify(`Updated library "${libDraft.name}"`);
      }
      setLibDraft(null);
      await onLibrariesChanged();
    } catch (err) {
      notify((err as Error).message);
    }
  };

  const plexSectionLabel = (key: string) => {
    if (!key) return null;
    const hit = plexSections.find((s) => s.key === key);
    return hit ? `${hit.title} (#${hit.key})` : `#${key}`;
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
          <label className="field">
            New Episode Check Interval (min, 0 = off)
            <input
              type="number"
              value={String(settings['schedule.show_monitor_interval_minutes'] ?? 360)}
              onChange={(e) => setVal('schedule.show_monitor_interval_minutes', Number(e.target.value))}
            />
          </label>
        </div>
      </div>

      <div className="card">
        <div className="page-head" style={{ marginBottom: 12 }}>
          <h2 style={{ margin: 0 }}>Libraries</h2>
          <button className="btn btn-primary btn-sm" onClick={openNewLibrary}>
            + Add Library
          </button>
        </div>
        <p className="media-sub" style={{ marginTop: -4, marginBottom: 12 }}>
          Each library must be linked to a <strong>Plex Section</strong> for Plex Sync to index its titles. Click <strong>Edit</strong> on any unlinked library below to connect it.
        </p>
        <table>
          <thead>
            <tr>
              <th>Name</th>
              <th>Kind</th>
              <th>Root Path</th>
              <th>qBit Category</th>
              <th>Plex Section</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {libraries.map((l) => {
              const secLabel = plexSectionLabel(l.plex_section_key);
              return (
                <tr key={l.id}>
                  <td>
                    <strong>{l.name}</strong>{' '}
                    {Boolean(l.is_default) && <span className="badge badge-blue">Default</span>}
                  </td>
                  <td>
                    {l.kind} ({l.series_type})
                  </td>
                  <td>
                    <code>{l.root_path || '—'}</code>
                  </td>
                  <td>{l.qbit_category || '—'}</td>
                  <td>
                    {secLabel ? (
                      <span className="badge badge-ok">{secLabel}</span>
                    ) : (
                      <span className="badge badge-warn">Not linked</span>
                    )}
                  </td>
                  <td>
                    <div className="row">
                      <button className="btn btn-sm" onClick={() => openEditLibrary(l)}>
                        Edit
                      </button>
                      <button className="btn btn-danger btn-sm" onClick={() => deleteLibrary(l.id)}>
                        Delete
                      </button>
                    </div>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {libDraft && (
        <div className="modal-backdrop" onClick={() => setLibDraft(null)}>
          <div className="modal" onClick={(e) => e.stopPropagation()}>
            <div className="page-head" style={{ marginBottom: 12 }}>
              <h2 style={{ margin: 0 }}>
                {libDraft.id == null ? 'Add Library' : `Edit Library: ${libDraft.name}`}
              </h2>
              <button className="btn btn-sm" onClick={() => setLibDraft(null)}>
                Close
              </button>
            </div>

            <div className="form-grid">
              <label className="field">
                Library Name *
                <input
                  value={libDraft.name}
                  placeholder="e.g. Movies, 4K Movies, Anime"
                  onChange={(e) => setLibDraft({ ...libDraft, name: e.target.value })}
                />
              </label>
              <label className="field">
                Media Kind
                <select
                  value={libDraft.kind}
                  onChange={(e) =>
                    setLibDraft({
                      ...libDraft,
                      kind: e.target.value as 'movie' | 'show',
                      plex_section_key: '',
                    })
                  }
                >
                  <option value="movie">Movie</option>
                  <option value="show">TV / Anime</option>
                </select>
              </label>
              <label className="field">
                Series Type
                <select
                  value={libDraft.series_type}
                  onChange={(e) =>
                    setLibDraft({ ...libDraft, series_type: e.target.value as 'standard' | 'anime' })
                  }
                >
                  <option value="standard">Standard</option>
                  <option value="anime">Anime</option>
                </select>
              </label>
              <label className="field">
                Plex Section * (required for Plex Sync)
                {plexSections.length > 0 ? (
                  <select
                    required
                    value={libDraft.plex_section_key}
                    onChange={(e) => {
                      const key = e.target.value;
                      const sec = plexSections.find((s) => s.key === key);
                      setLibDraft({
                        ...libDraft,
                        plex_section_key: key,
                        name: libDraft.name || (sec?.title ?? ''),
                        root_path: libDraft.root_path || (sec?.locations?.[0] ?? ''),
                      });
                    }}
                  >
                    <option value="">-- Select Plex Section (Required) --</option>
                    {plexSections
                      .filter((s) => s.kind === libDraft.kind)
                      .map((s) => (
                        <option key={s.key} value={s.key}>
                          {s.title} (#{s.key})
                        </option>
                      ))}
                  </select>
                ) : (
                  <input
                    required
                    placeholder="Plex section key (test Plex above to load list)"
                    value={libDraft.plex_section_key}
                    onChange={(e) => setLibDraft({ ...libDraft, plex_section_key: e.target.value })}
                  />
                )}
              </label>
              <label className="field">
                Root Path (container path)
                <input
                  value={libDraft.root_path}
                  placeholder="/media/movies"
                  onChange={(e) => setLibDraft({ ...libDraft, root_path: e.target.value })}
                />
              </label>
              <label className="field">
                Quality Profile
                <select
                  value={libDraft.quality_profile_id ?? ''}
                  onChange={(e) =>
                    setLibDraft({
                      ...libDraft,
                      quality_profile_id: e.target.value ? Number(e.target.value) : null,
                    })
                  }
                >
                  <option value="">Default profile</option>
                  {profiles
                    .filter((p) => p.kind === libDraft.kind)
                    .map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.name}
                      </option>
                    ))}
                </select>
              </label>
              <label className="field">
                qBittorrent Category
                <input
                  value={libDraft.qbit_category}
                  placeholder="e.g. movies, tv, anime"
                  onChange={(e) => setLibDraft({ ...libDraft, qbit_category: e.target.value })}
                />
              </label>
              <label className="field">
                Colon Replacement
                <select
                  value={libDraft.colon_replacement}
                  onChange={(e) => setLibDraft({ ...libDraft, colon_replacement: e.target.value })}
                >
                  <option value="smart">Smart (&quot; - &quot; or &quot;-&quot;)</option>
                  <option value="space_dash_space">Space Dash Space</option>
                  <option value="dash">Dash</option>
                  <option value="delete">Delete</option>
                </select>
              </label>
              <label className="field">
                Path Mapping From (qBit path)
                <input
                  value={libDraft.path_mapping_from}
                  placeholder="optional, e.g. /data/torrents"
                  onChange={(e) => setLibDraft({ ...libDraft, path_mapping_from: e.target.value })}
                />
              </label>
              <label className="field">
                Path Mapping To (Commissary path)
                <input
                  value={libDraft.path_mapping_to}
                  placeholder="optional, e.g. /downloads"
                  onChange={(e) => setLibDraft({ ...libDraft, path_mapping_to: e.target.value })}
                />
              </label>
              <label className="field">
                Folder Template ({'{Token}'})
                <input
                  value={libDraft.folder_template}
                  placeholder="{Movie CleanTitle} ({Release Year}) {tmdb-{TmdbId}}"
                  onChange={(e) => setLibDraft({ ...libDraft, folder_template: e.target.value })}
                />
              </label>
              <label className="field">
                File Naming Template ({'{Token}'})
                <input
                  value={libDraft.naming_template}
                  placeholder="{Series CleanTitle} - S{Season:00}E{Episode:00} [{Quality Title}]"
                  onChange={(e) => setLibDraft({ ...libDraft, naming_template: e.target.value })}
                />
              </label>
              {libDraft.kind === 'show' && (
                <label className="field">
                  Season Folder Template
                  <input
                    value={libDraft.season_folder_template}
                    placeholder="Season {Season:00}"
                    onChange={(e) =>
                      setLibDraft({ ...libDraft, season_folder_template: e.target.value })
                    }
                  />
                </label>
              )}
            </div>

            <div className="row" style={{ marginTop: 14 }}>
              <label className="row" style={{ fontSize: '0.85rem' }}>
                <input
                  type="checkbox"
                  checked={libDraft.auto_search}
                  onChange={(e) => setLibDraft({ ...libDraft, auto_search: e.target.checked })}
                />
                Auto-search wishlist
              </label>
              <label className="row" style={{ fontSize: '0.85rem' }}>
                <input
                  type="checkbox"
                  checked={libDraft.allow_upgrades}
                  onChange={(e) => setLibDraft({ ...libDraft, allow_upgrades: e.target.checked })}
                />
                Allow quality upgrades
              </label>
              <label className="row" style={{ fontSize: '0.85rem' }}>
                <input
                  type="checkbox"
                  checked={libDraft.is_default}
                  onChange={(e) => setLibDraft({ ...libDraft, is_default: e.target.checked })}
                />
                Default for {libDraft.kind}s
              </label>
            </div>

            <div className="row" style={{ marginTop: 16 }}>
              <button className="btn btn-primary" onClick={saveLibraryDraft}>
                {libDraft.id == null ? 'Add Library' : 'Save Changes'}
              </button>
              <button className="btn" onClick={() => setLibDraft(null)}>
                Cancel
              </button>
            </div>
          </div>
        </div>
      )}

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
