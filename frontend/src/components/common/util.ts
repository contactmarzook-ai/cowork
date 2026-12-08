export function basename(p: string): string {
  const parts = p.split(/[\\/]/).filter(Boolean);
  return parts[parts.length - 1] ?? p;
}

export function fmtBytes(n?: number | null): string {
  if (n === undefined || n === null || Number.isNaN(n)) return '';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  let v = n;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i++;
  }
  return `${v.toFixed(v >= 10 || i === 0 ? 0 : 1)} ${units[i]}`;
}

export function fmtDate(v?: string | number | null): string {
  if (v === undefined || v === null || v === '') return '';
  const d = typeof v === 'number' ? new Date(v < 1e12 ? v * 1000 : v) : new Date(v);
  if (Number.isNaN(d.getTime())) return String(v);
  return d.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
}

export function fileIcon(name: string, isDir = false): string {
  if (isDir) return '📁';
  const ext = name.split('.').pop()?.toLowerCase() ?? '';
  if (['xlsx', 'xls', 'xlsm', 'csv'].includes(ext)) return '📊';
  if (ext === 'pdf') return '📕';
  if (['png', 'jpg', 'jpeg', 'tif', 'tiff', 'gif', 'bmp'].includes(ext)) return '🖼️';
  if (['doc', 'docx', 'dotx', 'rtf'].includes(ext)) return '📘';
  if (['ppt', 'pptx', 'potx'].includes(ext)) return '📙';
  if (['zip', '7z', 'rar'].includes(ext)) return '🗜️';
  if (['txt', 'md'].includes(ext)) return '📝';
  if (['msg', 'eml'].includes(ext)) return '✉️';
  return '📄';
}

export const TIER_LABEL: Record<number, string> = { 1: 'Read', 2: 'Edit', 3: 'Approval' };
export const TIER_CLASS: Record<number, string> = {
  1: 'bg-slate-100 text-slate-600',
  2: 'bg-amber-100 text-amber-800',
  3: 'bg-red-100 text-red-700',
};
