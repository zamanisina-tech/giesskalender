// JPEG helpers (no DOM).

/** Remove APP1..APP15 and COM segments from a JPEG (keeps APP0/JFIF and all image data). */
export function stripJpegMetadata(b) {
  if (b[0] !== 0xff || b[1] !== 0xd8) return b;
  const out = [b.subarray(0, 2)];
  let i = 2;
  while (i + 4 <= b.length && b[i] === 0xff) {
    const marker = b[i + 1];
    if (marker === 0xda) break; // start of scan – rest is image data
    const len = (b[i + 2] << 8) | b[i + 3];
    const isMeta = (marker >= 0xe1 && marker <= 0xef) || marker === 0xfe;
    if (!isMeta) out.push(b.subarray(i, i + 2 + len));
    i += 2 + len;
  }
  out.push(b.subarray(i));
  const res = new Uint8Array(out.reduce((n, p) => n + p.length, 0));
  let o = 0;
  for (const p of out) { res.set(p, o); o += p.length; }
  return res;
}
