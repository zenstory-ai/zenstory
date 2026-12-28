/**
 * How long the object URL stays valid after the click. The browser may read the
 * Blob only after the handler returns, or after a save prompt is answered;
 * revoking earlier can cancel the download or leave an empty file.
 */
const REVOKE_DELAY_MS = 60_000;

/**
 * Trigger a browser file download for an in-memory Blob. Each call releases its
 * own object URL once the browser has had time to read it.
 */
export function downloadBlob(blob: Blob, filename: string): void {
  const objectUrl = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = objectUrl;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  document.body.removeChild(anchor);
  setTimeout(() => URL.revokeObjectURL(objectUrl), REVOKE_DELAY_MS);
}
