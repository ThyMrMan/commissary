import { useEffect, useState } from 'react';
import { api, type Library, type User } from '../api';

interface Props {
  currentUser: User;
  libraries: Library[];
  onLibrariesChanged: () => Promise<void>;
  onUserChanged: () => Promise<void>;
  notify: (msg: string) => void;
}

interface QualityProfile {
  id: number;
  name: string;
  kind: 'movie' | 'show';
  allowed_qualities: string[];
  cutoff_quality: string;
  upgrade_allowed: number | boolean;
  season_pack_preference: string;
  min_pack_episodes: number;
  reject_terms: string[];
  require_terms: string[];
  is_default: number | boolean;
}

interface ProfileDraft {
  id: number | null;
  name: string;
  kind: 'movie' | 'show';
  allowed_qualities: string[];
  cutoff_quality: string;
  upgrade_allowed: boolean;
  season_pack_preference: string;
  min_pack_episodes: number;
  reject_terms_text: string;
  require_terms_text: string;
  is_default: boolean;
}

const PACK_PREF_LABELS: Record<string, string> = {
  auto: 'Follow global',
  prefer_packs: 'Prefer season packs',
  only: 'Season packs only (finished seasons)',
  packs_only: 'Season packs only (always)',
  prefer_episodes: 'Prefer individual episodes',
  episodes_only: 'Individual episodes only',
};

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

export default function SettingsPage({
  currentUser,
  libraries,
  onLibrariesChanged,
  onUserChanged,
  notify,
}: Props) {
  const [settings, setSettings] = useState<Record<string, unknown>>({});
  const [qualityLadder, setQualityLadder] = useState<string[]>([]);
  const [users, setUsers] = useState<User[]>([]);
  const [profiles, setProfiles] = useState<QualityProfile[]>([]);
  const [plexSections, setPlexSections] = useState<
    Array<{ key: string; title: string; kind: string; locations: string[] }>
  >([]);
  const [migratePath, setMigratePath] = useState('');
  const [replaceDefaults, setReplaceDefaults] = useState(false);

  // Add / Edit library, quality profile & user modals
  const [libDraft, setLibDraft] = useState<LibraryDraft | null>(null);
  const [profDraft, setProfDraft] = useState<ProfileDraft | null>(null);
  const [newUserDraft, setNewUserDraft] = useState<{
    username: string;
    password: string;
    confirm: string;
    role: 'admin' | 'member';
    auto_approve: boolean;
  } | null>(null);
  const [pwDraft, setPwDraft] = useState<{
    userId: number;
    username: string;
    isSelf: boolean;
    hasPassword: boolean;
    currentPassword: string;
    newPassword: string;
    confirm: string;
  } | null>(null);

  const load = async () => {
    const [s, u, p] = await Promise.all([
      api<{ settings: Record<string, unknown>; quality_ladder: string[] }>('/api/settings'),
      api<{ users: User[] }>('/api/auth/users'),
      api<{ profiles: QualityProfile[] }>('/api/quality-profiles'),
    ]);
    setSettings(s.settings);
    setQualityLadder(s.quality_ladder || []);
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

  const saveSettingNow = async (key: string, value: unknown) => {
    setVal(key, value);
    try {
      const res = await api<{ settings: Record<string, unknown> }>('/api/settings', {
        method: 'PUT',
        body: JSON.stringify({ [key]: value }),
      });
      setSettings(res.settings);
      notify('Setting updated');
    } catch (err) {
      notify((err as Error).message);
    }
  };

  const saveSettings = async () => {
    const payload: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(settings)) {
      if (k === 'qbittorrent.download_paths' && typeof v === 'string') {
        payload[k] = v
          .split(',')
          .map((s) => s.trim())
          .filter(Boolean);
      } else {
        payload[k] = v === '__SET__' ? '__UNCHANGED__' : v;
      }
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

  const openNewProfile = () =>
    setProfDraft({
      id: null,
      name: '',
      kind: 'show',
      allowed_qualities: ['Bluray-1080p', 'WEBDL-1080p', 'WEBRip-1080p'],
      cutoff_quality: 'WEBDL-1080p',
      upgrade_allowed: true,
      season_pack_preference: 'auto',
      min_pack_episodes: Number(settings['acquisition.min_pack_episodes'] || 2),
      reject_terms_text: '',
      require_terms_text: '',
      is_default: false,
    });

  const openEditProfile = (p: QualityProfile) =>
    setProfDraft({
      id: p.id,
      name: p.name,
      kind: p.kind,
      allowed_qualities: p.allowed_qualities || [],
      cutoff_quality: p.cutoff_quality || 'WEBDL-1080p',
      upgrade_allowed: Boolean(p.upgrade_allowed),
      season_pack_preference: p.season_pack_preference || 'auto',
      min_pack_episodes: p.min_pack_episodes || 2,
      reject_terms_text: (p.reject_terms || []).join(', '),
      require_terms_text: (p.require_terms || []).join(', '),
      is_default: Boolean(p.is_default),
    });

  const saveProfileDraft = async () => {
    if (!profDraft || !profDraft.name.trim()) {
      notify('Profile name is required');
      return;
    }
    const split = (s: string) =>
      s
        .split(',')
        .map((x) => x.trim())
        .filter(Boolean);
    const body = {
      name: profDraft.name.trim(),
      kind: profDraft.kind,
      allowed_qualities: profDraft.allowed_qualities,
      cutoff_quality: profDraft.cutoff_quality,
      upgrade_allowed: profDraft.upgrade_allowed,
      season_pack_preference: profDraft.season_pack_preference,
      min_pack_episodes: Math.max(1, Number(profDraft.min_pack_episodes) || 2),
      reject_terms: split(profDraft.reject_terms_text),
      require_terms: split(profDraft.require_terms_text),
      is_default: profDraft.is_default,
    };
    try {
      if (profDraft.id == null) {
        await api('/api/quality-profiles', { method: 'POST', body: JSON.stringify(body) });
        notify('Quality profile created');
      } else {
        await api(`/api/quality-profiles/${profDraft.id}`, {
          method: 'PUT',
          body: JSON.stringify(body),
        });
        notify(`Updated profile "${profDraft.name}"`);
      }
      setProfDraft(null);
      await load();
    } catch (err) {
      notify((err as Error).message);
    }
  };

  const deleteProfile = async (id: number) => {
    await api(`/api/quality-profiles/${id}`, { method: 'DELETE' });
    await load();
    notify('Quality profile deleted');
  };

  const toggleAutoApprove = async (u: User) => {
    try {
      await api(`/api/auth/users/${u.id}`, {
        method: 'PATCH',
        body: JSON.stringify({ auto_approve: !u.auto_approve }),
      });
      await load();
      notify(`Updated auto-approve for ${u.username}`);
    } catch (err) {
      notify((err as Error).message);
    }
  };

  const changeUserRole = async (u: User, role: 'admin' | 'member') => {
    try {
      await api(`/api/auth/users/${u.id}`, {
        method: 'PATCH',
        body: JSON.stringify({ role }),
      });
      await load();
      notify(`Updated ${u.username} role to ${role}`);
    } catch (err) {
      notify((err as Error).message);
    }
  };

  const removeUser = async (u: User) => {
    if (!window.confirm(`Delete user "${u.username}"? Their pending requests will also be removed.`)) {
      return;
    }
    try {
      await api(`/api/auth/users/${u.id}`, { method: 'DELETE' });
      await load();
      notify(`Deleted user "${u.username}"`);
    } catch (err) {
      notify((err as Error).message);
    }
  };

  const createUser = async () => {
    if (!newUserDraft) return;
    if (!newUserDraft.username.trim()) {
      notify('Username is required');
      return;
    }
    if (newUserDraft.password.length < 6) {
      notify('Password must be at least 6 characters');
      return;
    }
    if (newUserDraft.password !== newUserDraft.confirm) {
      notify('Passwords do not match');
      return;
    }
    try {
      await api('/api/auth/users', {
        method: 'POST',
        body: JSON.stringify({
          username: newUserDraft.username.trim(),
          password: newUserDraft.password,
          role: newUserDraft.role,
          auto_approve: newUserDraft.auto_approve,
        }),
      });
      setNewUserDraft(null);
      await load();
      notify(`Created user "${newUserDraft.username.trim()}"`);
    } catch (err) {
      notify((err as Error).message);
    }
  };

  const openPasswordModal = (u: User) =>
    setPwDraft({
      userId: u.id,
      username: u.username,
      isSelf: u.id === currentUser.id,
      hasPassword: Boolean(u.has_password),
      currentPassword: '',
      newPassword: '',
      confirm: '',
    });

  const submitPasswordChange = async () => {
    if (!pwDraft) return;
    if (pwDraft.newPassword.length < 6) {
      notify('New password must be at least 6 characters');
      return;
    }
    if (pwDraft.newPassword !== pwDraft.confirm) {
      notify('New passwords do not match');
      return;
    }
    if (pwDraft.isSelf && pwDraft.hasPassword && !pwDraft.currentPassword) {
      notify('Current password is required');
      return;
    }
    try {
      if (pwDraft.isSelf) {
        await api('/api/auth/password', {
          method: 'POST',
          body: JSON.stringify({
            current_password: pwDraft.currentPassword || null,
            new_password: pwDraft.newPassword,
          }),
        });
        await onUserChanged();
      } else {
        await api(`/api/auth/users/${pwDraft.userId}`, {
          method: 'PATCH',
          body: JSON.stringify({ password: pwDraft.newPassword }),
        });
      }
      setPwDraft(null);
      await load();
      notify(`Password updated for ${pwDraft.username}`);
    } catch (err) {
      notify((err as Error).message);
    }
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
            Download Root Paths (container path, comma-separated)
            <input
              placeholder="/media/downloads/complete"
              value={
                Array.isArray(settings['qbittorrent.download_paths'])
                  ? (settings['qbittorrent.download_paths'] as string[]).join(', ')
                  : String(settings['qbittorrent.download_paths'] ?? '')
              }
              onChange={(e) => setVal('qbittorrent.download_paths', e.target.value)}
            />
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
          <label className="field">
            Global Season Pack Preference
            <select
              value={String(settings['acquisition.season_pack_preference'] || 'prefer_packs')}
              onChange={(e) => {
                const v = e.target.value;
                setVal('acquisition.season_pack_preference', v);
                setVal('acquisition.season_pack_first', v !== 'episodes_only' && v !== 'prefer_episodes');
              }}
            >
              <option value="prefer_packs">Prefer season packs (fall back to episodes)</option>
              <option value="only">Season packs only — wait for finished season</option>
              <option value="packs_only">Season packs only (always)</option>
              <option value="episodes_only">Individual episodes only</option>
            </select>
          </label>
          <label className="field">
            Min Missing Episodes for Season Pack
            <input
              type="number"
              min={1}
              value={String(settings['acquisition.min_pack_episodes'] ?? 2)}
              onChange={(e) => setVal('acquisition.min_pack_episodes', Math.max(1, Number(e.target.value)))}
            />
          </label>
          <label className="field">
            Finished-Season Quiet Window (days)
            <input
              type="number"
              min={1}
              value={String(settings['acquisition.season_pack_quiet_days'] ?? 14)}
              onChange={(e) => setVal('acquisition.season_pack_quiet_days', Math.max(1, Number(e.target.value)))}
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
        <div className="page-head" style={{ marginBottom: 12 }}>
          <h2 style={{ margin: 0 }}>Quality Profiles</h2>
          <button className="btn btn-primary btn-sm" onClick={openNewProfile}>
            + Add Profile
          </button>
        </div>
        <table>
          <thead>
            <tr>
              <th>Name</th>
              <th>Kind</th>
              <th>Cutoff</th>
              <th>Season Packs</th>
              <th>Upgrades</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {profiles.map((p) => (
              <tr key={p.id}>
                <td>
                  <strong>{p.name}</strong>{' '}
                  {Boolean(p.is_default) && <span className="badge badge-blue">Default</span>}
                </td>
                <td>{p.kind}</td>
                <td>
                  <span className="badge badge-ok">{p.cutoff_quality}</span>
                </td>
                <td>
                  {p.kind === 'show' ? (
                    <span className="badge">
                      {PACK_PREF_LABELS[p.season_pack_preference] || p.season_pack_preference} (min {p.min_pack_episodes})
                    </span>
                  ) : (
                    '—'
                  )}
                </td>
                <td>{p.upgrade_allowed ? 'Yes' : 'No'}</td>
                <td>
                  <div className="row">
                    <button className="btn btn-sm" onClick={() => openEditProfile(p)}>
                      Edit
                    </button>
                    <button className="btn btn-danger btn-sm" onClick={() => deleteProfile(p.id)}>
                      Delete
                    </button>
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {profDraft && (
        <div className="modal-backdrop" onClick={() => setProfDraft(null)}>
          <div className="modal" onClick={(e) => e.stopPropagation()}>
            <div className="page-head" style={{ marginBottom: 12 }}>
              <h2 style={{ margin: 0 }}>
                {profDraft.id == null ? 'Add Quality Profile' : `Edit Profile: ${profDraft.name}`}
              </h2>
              <button className="btn btn-sm" onClick={() => setProfDraft(null)}>
                Close
              </button>
            </div>
            <div className="form-grid">
              <label className="field">
                Profile Name *
                <input
                  value={profDraft.name}
                  onChange={(e) => setProfDraft({ ...profDraft, name: e.target.value })}
                />
              </label>
              <label className="field">
                Kind
                <select
                  value={profDraft.kind}
                  onChange={(e) =>
                    setProfDraft({ ...profDraft, kind: e.target.value as 'movie' | 'show' })
                  }
                >
                  <option value="movie">Movie</option>
                  <option value="show">TV / Anime</option>
                </select>
              </label>
              <label className="field">
                Cutoff Quality (stop upgrading here)
                <select
                  value={profDraft.cutoff_quality}
                  onChange={(e) => setProfDraft({ ...profDraft, cutoff_quality: e.target.value })}
                >
                  {qualityLadder.map((q) => (
                    <option key={q} value={q}>
                      {q}
                    </option>
                  ))}
                </select>
              </label>
              {profDraft.kind === 'show' && (
                <>
                  <label className="field">
                    Season Pack Preference
                    <select
                      value={profDraft.season_pack_preference}
                      onChange={(e) =>
                        setProfDraft({ ...profDraft, season_pack_preference: e.target.value })
                      }
                    >
                      <option value="auto">Follow global setting</option>
                      <option value="prefer_packs">Prefer season packs (fall back to episodes)</option>
                      <option value="only">Season packs only — wait for finished season</option>
                      <option value="packs_only">Season packs only (always)</option>
                      <option value="prefer_episodes">Prefer individual episodes</option>
                      <option value="episodes_only">Individual episodes only</option>
                    </select>
                  </label>
                  <label className="field">
                    Min Missing Episodes for Season Pack
                    <input
                      type="number"
                      min={1}
                      value={profDraft.min_pack_episodes}
                      onChange={(e) =>
                        setProfDraft({
                          ...profDraft,
                          min_pack_episodes: Math.max(1, Number(e.target.value)),
                        })
                      }
                    />
                  </label>
                </>
              )}
              <label className="field">
                Reject Terms (comma-separated)
                <input
                  placeholder="CAM, TS, HC"
                  value={profDraft.reject_terms_text}
                  onChange={(e) => setProfDraft({ ...profDraft, reject_terms_text: e.target.value })}
                />
              </label>
              <label className="field">
                Require Terms (comma-separated)
                <input
                  value={profDraft.require_terms_text}
                  onChange={(e) => setProfDraft({ ...profDraft, require_terms_text: e.target.value })}
                />
              </label>
            </div>
            <div style={{ marginTop: 12 }}>
              <div className="media-sub" style={{ marginBottom: 6 }}>
                Allowed Qualities (leave all unchecked to allow any):
              </div>
              <div className="row" style={{ gap: 8 }}>
                {qualityLadder
                  .slice()
                  .reverse()
                  .map((q) => {
                    const on = profDraft.allowed_qualities.includes(q);
                    return (
                      <label key={q} className="row" style={{ fontSize: '0.8rem', gap: 4 }}>
                        <input
                          type="checkbox"
                          checked={on}
                          onChange={(e) => {
                            const next = e.target.checked
                              ? [...profDraft.allowed_qualities, q]
                              : profDraft.allowed_qualities.filter((x) => x !== q);
                            setProfDraft({ ...profDraft, allowed_qualities: next });
                          }}
                        />
                        {q}
                      </label>
                    );
                  })}
              </div>
            </div>
            <div className="row" style={{ marginTop: 12 }}>
              <label className="row" style={{ fontSize: '0.85rem' }}>
                <input
                  type="checkbox"
                  checked={profDraft.upgrade_allowed}
                  onChange={(e) => setProfDraft({ ...profDraft, upgrade_allowed: e.target.checked })}
                />
                Allow upgrades until cutoff
              </label>
              <label className="row" style={{ fontSize: '0.85rem' }}>
                <input
                  type="checkbox"
                  checked={profDraft.is_default}
                  onChange={(e) => setProfDraft({ ...profDraft, is_default: e.target.checked })}
                />
                Default for {profDraft.kind}s
              </label>
            </div>
            <div className="row" style={{ marginTop: 16 }}>
              <button className="btn btn-primary" onClick={saveProfileDraft}>
                Save Profile
              </button>
              <button className="btn" onClick={() => setProfDraft(null)}>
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
        <div className="page-head" style={{ marginBottom: 12 }}>
          <h2 style={{ margin: 0 }}>Users &amp; Access</h2>
          <div className="row">
            <button
              className="btn btn-sm"
              onClick={() => openPasswordModal(currentUser)}
            >
              Change My Password
            </button>
            <button
              className="btn btn-primary btn-sm"
              onClick={() =>
                setNewUserDraft({
                  username: '',
                  password: '',
                  confirm: '',
                  role: 'member',
                  auto_approve: false,
                })
              }
            >
              + Add User
            </button>
          </div>
        </div>
        <div className="row" style={{ marginBottom: 14, gap: 18 }}>
          <label className="row" style={{ fontSize: '0.85rem' }}>
            <input
              type="checkbox"
              checked={Boolean(settings['security.allow_plex_signup'] ?? true)}
              onChange={(e) => void saveSettingNow('security.allow_plex_signup', e.target.checked)}
            />
            Allow new Plex server users to sign in
          </label>
          <label className="row" style={{ fontSize: '0.85rem' }}>
            <input
              type="checkbox"
              checked={Boolean(settings['security.default_auto_approve'] ?? false)}
              onChange={(e) => void saveSettingNow('security.default_auto_approve', e.target.checked)}
            />
            Auto-approve requests from new Plex users
          </label>
        </div>
        <table>
          <thead>
            <tr>
              <th>Username</th>
              <th>Role</th>
              <th>Auto-Approve</th>
              <th>Last Login</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {users.map((u) => {
              const isSelf = u.id === currentUser.id;
              return (
                <tr key={u.id}>
                  <td>
                    <strong>{u.username}</strong>{' '}
                    {isSelf && <span className="badge badge-blue">You</span>}{' '}
                    {u.plex_username && (
                      <span className="badge">Plex: {u.plex_username}</span>
                    )}{' '}
                    {u.has_password && <span className="badge">Local</span>}
                  </td>
                  <td>
                    <select
                      value={u.role}
                      disabled={isSelf}
                      onChange={(e) => changeUserRole(u, e.target.value as 'admin' | 'member')}
                    >
                      <option value="admin">Admin</option>
                      <option value="member">Member</option>
                    </select>
                  </td>
                  <td>
                    <button className="btn btn-sm" onClick={() => toggleAutoApprove(u)}>
                      {u.auto_approve ? 'Enabled' : 'Disabled'}
                    </button>
                  </td>
                  <td style={{ fontSize: '0.82rem', color: 'var(--muted)' }}>
                    {u.last_login_at ? u.last_login_at.slice(0, 16).replace('T', ' ') : 'Never'}
                  </td>
                  <td>
                    <div className="row">
                      <button className="btn btn-sm" onClick={() => openPasswordModal(u)}>
                        {isSelf ? 'Change Password' : 'Set Password'}
                      </button>
                      {!isSelf && (
                        <button className="btn btn-danger btn-sm" onClick={() => removeUser(u)}>
                          Delete
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {newUserDraft && (
        <div className="modal-backdrop" onClick={() => setNewUserDraft(null)}>
          <div className="modal" onClick={(e) => e.stopPropagation()}>
            <div className="page-head" style={{ marginBottom: 12 }}>
              <h2 style={{ margin: 0 }}>Add Local User</h2>
              <button className="btn btn-sm" onClick={() => setNewUserDraft(null)}>
                Close
              </button>
            </div>
            <div className="form-grid">
              <label className="field">
                Username *
                <input
                  value={newUserDraft.username}
                  placeholder="username"
                  onChange={(e) => setNewUserDraft({ ...newUserDraft, username: e.target.value })}
                />
              </label>
              <label className="field">
                Role
                <select
                  value={newUserDraft.role}
                  onChange={(e) =>
                    setNewUserDraft({
                      ...newUserDraft,
                      role: e.target.value as 'admin' | 'member',
                    })
                  }
                >
                  <option value="member">Member</option>
                  <option value="admin">Admin</option>
                </select>
              </label>
              <label className="field">
                Password * (min 6 chars)
                <input
                  type="password"
                  value={newUserDraft.password}
                  onChange={(e) => setNewUserDraft({ ...newUserDraft, password: e.target.value })}
                />
              </label>
              <label className="field">
                Confirm Password *
                <input
                  type="password"
                  value={newUserDraft.confirm}
                  onChange={(e) => setNewUserDraft({ ...newUserDraft, confirm: e.target.value })}
                />
              </label>
            </div>
            <div className="row" style={{ marginTop: 12 }}>
              <label className="row" style={{ fontSize: '0.85rem' }}>
                <input
                  type="checkbox"
                  checked={newUserDraft.auto_approve}
                  onChange={(e) =>
                    setNewUserDraft({ ...newUserDraft, auto_approve: e.target.checked })
                  }
                />
                Auto-approve media requests
              </label>
            </div>
            <div className="row" style={{ marginTop: 16 }}>
              <button className="btn btn-primary" onClick={createUser}>
                Create User
              </button>
              <button className="btn" onClick={() => setNewUserDraft(null)}>
                Cancel
              </button>
            </div>
          </div>
        </div>
      )}

      {pwDraft && (
        <div className="modal-backdrop" onClick={() => setPwDraft(null)}>
          <div className="modal" onClick={(e) => e.stopPropagation()}>
            <div className="page-head" style={{ marginBottom: 12 }}>
              <h2 style={{ margin: 0 }}>
                {pwDraft.isSelf
                  ? 'Change Your Password'
                  : `Set Password for ${pwDraft.username}`}
              </h2>
              <button className="btn btn-sm" onClick={() => setPwDraft(null)}>
                Close
              </button>
            </div>
            <div className="form-grid">
              {pwDraft.isSelf && pwDraft.hasPassword && (
                <label className="field">
                  Current Password *
                  <input
                    type="password"
                    value={pwDraft.currentPassword}
                    onChange={(e) => setPwDraft({ ...pwDraft, currentPassword: e.target.value })}
                  />
                </label>
              )}
              <label className="field">
                New Password * (min 6 chars)
                <input
                  type="password"
                  value={pwDraft.newPassword}
                  onChange={(e) => setPwDraft({ ...pwDraft, newPassword: e.target.value })}
                />
              </label>
              <label className="field">
                Confirm New Password *
                <input
                  type="password"
                  value={pwDraft.confirm}
                  onChange={(e) => setPwDraft({ ...pwDraft, confirm: e.target.value })}
                />
              </label>
            </div>
            <div className="row" style={{ marginTop: 16 }}>
              <button className="btn btn-primary" onClick={submitPasswordChange}>
                Update Password
              </button>
              <button className="btn" onClick={() => setPwDraft(null)}>
                Cancel
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
