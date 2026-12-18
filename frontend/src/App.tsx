import { useEffect, useState } from 'react';
import { api, type Library, type User } from './api';
import ActivityPage from './pages/ActivityPage';
import AuthPage from './pages/AuthPage';
import DiscoverPage from './pages/DiscoverPage';
import LibraryPage from './pages/LibraryPage';
import ManualImportPage from './pages/ManualImportPage';
import RequestsPage from './pages/RequestsPage';
import SettingsPage from './pages/SettingsPage';

type Tab = 'discover' | 'requests' | 'library' | 'activity' | 'import' | 'settings';

export default function App() {
  const [user, setUser] = useState<User | null>(null);
  const [needsSetup, setNeedsSetup] = useState(false);
  const [plexEnabled, setPlexEnabled] = useState(true);
  const [loading, setLoading] = useState(true);
  const [tab, setTab] = useState<Tab>('discover');
  const [libraries, setLibraries] = useState<Library[]>([]);
  const [toast, setToast] = useState<string | null>(null);
  const [eventTick, setEventTick] = useState(0);

  const notify = (msg: string) => {
    setToast(msg);
    setTimeout(() => setToast((cur) => (cur === msg ? null : cur)), 3500);
  };

  const refreshMe = async () => {
    try {
      const me = await api<{ user: User | null; needs_setup: boolean; plex_enabled: boolean }>(
        '/api/auth/me',
      );
      setUser(me.user);
      setNeedsSetup(me.needs_setup);
      setPlexEnabled(me.plex_enabled);
      if (me.user) {
        const libs = await api<{ libraries: Library[] }>('/api/libraries');
        setLibraries(libs.libraries);
      }
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void refreshMe();
  }, []);

  useEffect(() => {
    if (!user) return;
    const es = new EventSource('/api/events');
    const bump = () => setEventTick((n) => n + 1);
    es.addEventListener('download:update', bump);
    es.addEventListener('job:update', bump);
    es.addEventListener('request:update', bump);
    return () => es.close();
  }, [user]);

  if (loading) {
    return <div style={{ padding: 40, color: 'var(--muted)' }}>Loading Commissary…</div>;
  }

  if (!user) {
    return (
      <AuthPage
        needsSetup={needsSetup}
        plexEnabled={plexEnabled}
        onSignedIn={async () => {
          await refreshMe();
        }}
      />
    );
  }

  const logout = async () => {
    await api('/api/auth/logout', { method: 'POST' });
    setUser(null);
  };

  return (
    <div className="layout">
      <aside className="sidebar">
        <div className="brand">
          Commissary <span>v2</span>
        </div>
        <button
          className={`nav-btn ${tab === 'discover' ? 'active' : ''}`}
          onClick={() => setTab('discover')}
        >
          Discover &amp; Search
        </button>
        <button
          className={`nav-btn ${tab === 'requests' ? 'active' : ''}`}
          onClick={() => setTab('requests')}
        >
          Requests
        </button>
        <button
          className={`nav-btn ${tab === 'library' ? 'active' : ''}`}
          onClick={() => setTab('library')}
        >
          Library
        </button>
        <button
          className={`nav-btn ${tab === 'activity' ? 'active' : ''}`}
          onClick={() => setTab('activity')}
        >
          Wishlist &amp; Activity
        </button>
        {user.is_admin && (
          <>
            <button
              className={`nav-btn ${tab === 'import' ? 'active' : ''}`}
              onClick={() => setTab('import')}
            >
              Manual Import
            </button>
            <button
              className={`nav-btn ${tab === 'settings' ? 'active' : ''}`}
              onClick={() => setTab('settings')}
            >
              Settings
            </button>
          </>
        )}
        <div className="sidebar-foot">
          <div>
            <strong>{user.username}</strong>{' '}
            <span className="badge">{user.is_admin ? 'Admin' : 'Member'}</span>
          </div>
          <button className="btn btn-sm" onClick={logout}>
            Sign out
          </button>
        </div>
      </aside>

      <main className="main">
        {tab === 'discover' && (
          <DiscoverPage user={user} libraries={libraries} notify={notify} />
        )}
        {tab === 'requests' && (
          <RequestsPage
            user={user}
            libraries={libraries}
            eventTick={eventTick}
            notify={notify}
          />
        )}
        {tab === 'library' && (
          <LibraryPage user={user} libraries={libraries} notify={notify} />
        )}
        {tab === 'activity' && (
          <ActivityPage user={user} eventTick={eventTick} notify={notify} />
        )}
        {tab === 'import' && user.is_admin && (
          <ManualImportPage libraries={libraries} notify={notify} />
        )}
        {tab === 'settings' && user.is_admin && (
          <SettingsPage
            currentUser={user}
            libraries={libraries}
            onLibrariesChanged={async () => {
              const libs = await api<{ libraries: Library[] }>('/api/libraries');
              setLibraries(libs.libraries);
            }}
            onUserChanged={refreshMe}
            notify={notify}
          />
        )}
      </main>
      {toast && <div className="toast">{toast}</div>}
    </div>
  );
}
