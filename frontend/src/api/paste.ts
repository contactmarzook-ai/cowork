import { api } from './client';

const IMAGE_TYPES = ['image/png', 'image/jpeg', 'image/webp', 'image/gif', 'image/bmp'];

interface ClipboardLike {
  clipboardData: { items?: ArrayLike<{ kind: string; type: string; getAsFile(): File | null }> | null } | null;
}

/** The first image on the clipboard of a paste event (a screenshot, a copied picture), else null. */
export function clipboardImage(e: ClipboardLike): File | null {
  const items = e.clipboardData?.items;
  if (!items) return null;
  for (let i = 0; i < items.length; i++) {
    const it = items[i];
    if (it.kind === 'file' && IMAGE_TYPES.includes(it.type)) return it.getAsFile();
  }
  return null;
}

function dataUrl(f: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result));
    r.onerror = () => reject(r.error ?? new Error('Could not read the pasted image'));
    r.readAsDataURL(f);
  });
}

/** Save a pasted image under the app's clipboard_uploads folder; returns its path for a context chip. */
export async function uploadPastedImage(f: File): Promise<{ path: string; name: string }> {
  if (f.size > 15 * 1024 * 1024) throw new Error('Pasted images are limited to 15 MB');
  return api.uploadClipboard(await dataUrl(f), f.type || 'image/png');
}
