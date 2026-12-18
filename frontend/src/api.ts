export interface User {
  id: number;
  username: string;
  role: 'admin' | 'member';
  is_admin: boolean;
  auto_approve: boolean;
  plex_username?: string | null;
  plex_thumb?: string | null;
  has_password?: boolean;
  created_at?: string | null;
  last_login_at?: string | null;
}

export interface Library {
  id: number;
  name: string;
  kind: 'movie' | 'show';
  series_type: 'standard' | 'anime';
  root_path: string;
  plex_section_key: string;
  qbit_category: string;
  path_mapping_from: string;
  path_mapping_to: string;
  quality_profile_id: number | null;
  quality_profile_name?: string | null;
  folder_template: string;
  naming_template: string;
  season_folder_template: string;
  colon_replacement: string;
  auto_search: number | boolean;
  allow_upgrades: number | boolean;
  is_default: number | boolean;
}

export async function api<T = unknown>(path: string, init?: RequestInit): Promise<T> {
  const headers: Record<string, string> = {};
  if (!(init?.body instanceof FormData)) {
    headers['Content-Type'] = 'application/json';
  }
  const resp = await fetch(path, {
    credentials: 'same-origin',
    ...init,
    headers: { ...headers, ...(init?.headers as Record<string, string> | undefined) },
  });
  const text = await resp.text();
  let data: unknown = {};
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    data = { detail: text };
  }
  if (!resp.ok) {
    const msg = (data as { detail?: string }).detail || `HTTP ${resp.status}`;
    throw new Error(msg);
  }
  return data as T;
}

export function fmtBytes(bytes: number | null | undefined): string {
  const b = Number(bytes || 0);
  if (b <= 0) return '—';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  let v = b;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i += 1;
  }
  return `${v.toFixed(i >= 2 ? 2 : 0)} ${units[i]}`;
}
