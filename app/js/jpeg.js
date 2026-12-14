// JPEG helpers (no DOM).

const isFrame = (marker) => marker >= 0xc0 && marker <= 0xc2;
const isMetadata = (marker) => (marker >= 0xe0 && marker <= 0xef) || marker === 0xfe;

/** Validate JPEG framing and remove metadata across all scans and after the end marker. */
export function stripJpegMetadata(bytes) {
  const invalid = () => new Error('Ungültiges Foto');
  if (bytes[0] !== 0xff || bytes[1] !== 0xd8) throw invalid();

  const out = new Uint8Array(bytes.length);
  out.set(bytes.subarray(0, 2));
  let written = 2;
  let i = 2;
  let components = 0;
  let scanned = false;
  while (i < bytes.length) {
    if (bytes[i++] !== 0xff) throw invalid();
    while (bytes[i] === 0xff) i++; // optional fill before a marker
    const marker = bytes[i++];
    if (marker === 0xd9 && scanned) {
      out[written++] = 0xff;
      out[written++] = marker;
      return out.slice(0, written);
    }
    const length = (bytes[i] << 8) | bytes[i + 1];
    const end = i + length;
    if (length < 2 || end > bytes.length) throw invalid();

    if (isFrame(marker)) {
      if (components || length < 11 || bytes[i + 2] !== 8) throw invalid();
      const height = (bytes[i + 3] << 8) | bytes[i + 4];
      const width = (bytes[i + 5] << 8) | bytes[i + 6];
      components = bytes[i + 7];
      if (!components || length !== 8 + 3 * components || !width || !height ||
          width > 4096 || height > 4096 || width * height > 4_194_304) throw invalid();
    } else if (marker === 0xda) {
      const count = bytes[i + 2];
      if (!components || !count || count > components || length !== 6 + 2 * count) throw invalid();
      scanned = true;
    } else if (!isMetadata(marker) && ![0xc4, 0xdb, 0xdd].includes(marker)) {
      throw invalid();
    }

    // Keep an ordinary thumbnail-free JFIF header. Other APP0 payloads can contain images.
    const jfif = marker === 0xe0 && length === 16 && bytes[i + 2] === 0x4a &&
      bytes[i + 3] === 0x46 && bytes[i + 4] === 0x49 && bytes[i + 5] === 0x46 &&
      bytes[i + 6] === 0 && bytes[i + 14] === 0 && bytes[i + 15] === 0;
    if (!isMetadata(marker) || jfif) {
      out[written++] = 0xff;
      out[written++] = marker;
      out.set(bytes.subarray(i, end), written);
      written += length;
    }
    i = end;
    if (marker === 0xda) {
      // Scan bytes can contain stuffed FF00 bytes and restart markers without ending the scan.
      while (i < bytes.length) {
        if (bytes[i++] !== 0xff) continue;
        const start = i - 1;
        while (bytes[i] === 0xff) i++;
        const next = bytes[i++];
        if (next === 0 || (next >= 0xd0 && next <= 0xd7)) continue;
        i = start;
        break;
      }
      out.set(bytes.subarray(end, i), written);
      written += i - end;
    }
  }
  throw invalid();
}
