import { type FormEvent, useState } from 'react';
import { api } from '../api';

interface Props {
  needsSetup: boolean;
  plexEnabled: boolean;
  onSignedIn: () => Promise<void>;
}

export default function AuthPage({ needsSetup, plexEnabled, onSignedIn }: Props) {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [plexWaiting, setPlexWaiting] = useState(false);

  const submitLocal = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      await api(needsSetup ? '/api/auth/setup' : '/api/auth/login', {
        method: 'POST',
        body: JSON.stringify({ username, password }),
      });
      await onSignedIn();
    } catch (err) {
      setError((err as Error).message);
    }
  };

  const signInWithPlex = async () => {
    setError(null);
    setPlexWaiting(true);
    try {
      const pin = await api<{ pin_id: number; auth_url: string }>('/api/auth/plex/pin', {
        method: 'POST',
        body: JSON.stringify({}),
      });
      window.open(pin.auth_url, '_blank', 'noopener,noreferrer');
      for (let i = 0; i < 60; i++) {
        await new Promise((r) => setTimeout(r, 2000));
        const res = await api<{ authenticated: boolean }>(`/api/auth/plex/pin/${pin.pin_id}`);
        if (res.authenticated) {
          await onSignedIn();
          return;
        }
      }
      setError('Plex sign-in timed out. Please try again.');
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setPlexWaiting(false);
    }
  };

  return (
    <div className="auth-box">
      <h1 style={{ marginTop: 0 }}>Commissary</h1>
      <p style={{ color: 'var(--muted)', marginTop: -8 }}>
        {needsSetup
          ? 'Create your initial administrator account.'
          : 'Sign in to request and manage movies, TV shows & anime.'}
      </p>

      {error && (
        <div className="card" style={{ borderColor: 'var(--danger)', color: 'var(--danger)' }}>
          {error}
        </div>
      )}

      {!needsSetup && plexEnabled && (
        <div style={{ marginBottom: 16 }}>
          <button
            className="btn btn-primary"
            style={{ width: '100%' }}
            disabled={plexWaiting}
            onClick={signInWithPlex}
          >
            {plexWaiting ? 'Waiting for Plex authorization…' : 'Sign in with Plex'}
          </button>
          <div style={{ textAlign: 'center', color: 'var(--muted)', margin: '14px 0', fontSize: '0.8rem' }}>
            or local account
          </div>
        </div>
      )}

      <form className="col" onSubmit={submitLocal}>
        <label className="field">
          Username
          <input value={username} onChange={(e) => setUsername(e.target.value)} required autoFocus />
        </label>
        <label className="field">
          Password
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
            minLength={6}
          />
        </label>
        <button className="btn btn-primary" type="submit">
          {needsSetup ? 'Create Admin Account' : 'Sign in'}
        </button>
      </form>
    </div>
  );
}
