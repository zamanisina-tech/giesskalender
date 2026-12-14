// On-device plant recognition with CLIP. No image ever leaves the device.
//
// Score per species = (1-W_TEXT) * kNN image similarity (reference photos, shipped as
// int8 embeddings only) + W_TEXT * zero-shot text similarity. Photos the user confirmed
// earlier are added as extra references, so recognition improves with use.
import { env, AutoProcessor, CLIPVisionModelWithProjection, RawImage } from '../vendor/transformers.min.js';

export const MODEL_ID = 'Xenova/clip-vit-base-patch16';
export const K = 3;
export const W_TEXT = 0.6;

let ready = null;

function configure(base) {
  env.allowRemoteModels = false;          // never download models from third parties at runtime
  env.allowLocalModels = true;
  env.localModelPath = new URL('models/', base).href;
  env.useBrowserCache = false;            // the service worker caches the model (avoid a 2nd copy)
  env.backends.onnx.wasm.wasmPaths = new URL('vendor/', base).href;
  env.backends.onnx.wasm.proxy = false;
}

async function getJSON(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${url}: ${r.status}`);
  return r.json();
}

export function decodePrototypes(p, validLabels = null) {
  if (!p || typeof p !== 'object' || p.dim !== 512 || p.scale !== 127 ||
      !Array.isArray(p.labels) || typeof p.data !== 'string') {
    throw new Error('Ungültige Prototyp-Metadaten');
  }
  const bin = atob(p.data);
  if (bin.length !== p.labels.length * p.dim) {
    throw new Error('Ungültige Prototyp-Datenlänge');
  }
  const q = new Int8Array(bin.length);
  for (let i = 0; i < bin.length; i++) q[i] = (bin.charCodeAt(i) << 24) >> 24;
  const vecs = [];
  for (let i = 0; i < p.labels.length; i++) {
    const label = p.labels[i];
    if (typeof label !== 'string' || !label || (validLabels && !validLabels.has(label))) {
      throw new Error('Ungültiges Prototyp-Label');
    }
    const v = new Float32Array(p.dim);
    let normSq = 0;
    for (let k = 0; k < p.dim; k++) {
      const raw = q[i * p.dim + k];
      if (raw < -127 || raw > 127) throw new Error('Ungültiger Prototyp-Bytewert');
      v[k] = raw / p.scale;
      if (!Number.isFinite(v[k])) throw new Error('Ungültiger Prototyp-Wert');
      normSq += v[k] * v[k];
    }
    const norm = Math.sqrt(normSq);
    if (!Number.isFinite(norm) || norm < 0.9 || norm > 1.1) {
      throw new Error('Ungültige Prototyp-Norm');
    }
    vecs.push(v);
  }
  return { labels: p.labels, vecs };
}

/** Loads model + precomputed embeddings. `base` = app root URL. */
export function loadClassifier(base = new URL('../', import.meta.url).href) {
  if (!ready) {
    ready = (async () => {
      configure(base);
      const [processor, model, text, rawProtos] = await Promise.all([
        AutoProcessor.from_pretrained(MODEL_ID),
        CLIPVisionModelWithProjection.from_pretrained(MODEL_ID, { dtype: 'q8', device: 'wasm' }),
        getJSON(new URL('data/text-embeddings.json', base)),
        getJSON(new URL('data/prototypes.json', base)).catch(() => null),
      ]);
      const validLabels = new Set(Array.isArray(text.labels) ? text.labels : []);
      let protos = { labels: [], vecs: [] };
      if (rawProtos) {
        try { protos = decodePrototypes(rawProtos, validLabels); } catch { /* text-only fallback */ }
      }
      return { processor, model, text, protos };
    })();
    ready.catch(() => { ready = null; });
  }
  return ready;
}

function normalize(v) {
  let n = 0;
  for (const x of v) n += x * x;
  n = Math.sqrt(n) || 1;
  return Float32Array.from(v, (x) => x / n);
}

const dot = (a, b) => { let s = 0; for (let k = 0; k < a.length; k++) s += a[k] * b[k]; return s; };

export async function embedImage(blob) {
  const { processor, model } = await loadClassifier();
  const image = await RawImage.fromBlob(blob);
  const inputs = await processor(image);
  const { image_embeds } = await model(inputs);
  return normalize(image_embeds.data);
}

/**
 * Returns [{id, score}] sorted by probability.
 * `userRefs` = [{id, vec}] embeddings of photos the user confirmed earlier.
 */
export async function classify(blob, userRefs = [], embedding = null) {
  const c = await loadClassifier();
  if (!c.protos.labels.length) {
    // a transient failure fetching the prototypes must not disable kNN until the next reload
    try {
      const validLabels = new Set(Array.isArray(c.text.labels) ? c.text.labels : []);
      c.protos = decodePrototypes(await getJSON(new URL('../data/prototypes.json', import.meta.url)), validLabels);
    } catch { /* text-only */ }
  }
  const img = embedding || await embedImage(blob);
  return rank(img, c, userRefs);
}

export function rank(img, { text, protos }, userRefs = []) {
  const byId = new Map();
  const add = (id, s) => { if (!byId.has(id)) byId.set(id, []); byId.get(id).push(s); };
  protos.labels.forEach((id, i) => add(id, dot(protos.vecs[i], img)));
  // user-confirmed photos count double – they show the actual plants in her home
  for (const r of userRefs) { const s = dot(r.vec, img); add(r.id, s); add(r.id, s); }
  // Only species the model can tell apart reliably are suggested (those with shipped reference
  // embeddings, see tools/build_prototypes.py) – plus every species she has confirmed herself.
  // All other species remain selectable via search. Without prototypes, fall back to all labels.
  const active = byId.size ? text.labels.map((id, i) => [id, i]).filter(([id]) => byId.has(id))
    : text.labels.map((id, i) => [id, i]);
  const logits = active.map(([id, i]) => {
    const sims = (byId.get(id) || []).sort((a, b) => b - a).slice(0, K);
    const knn = sims.length ? sims.reduce((a, b) => a + b, 0) / sims.length : 0;
    return 100 * ((1 - W_TEXT) * knn + W_TEXT * dot(text.vectors[i], img));
  });
  const m = Math.max(...logits);
  const ex = logits.map((l) => Math.exp(l - m));
  const z = ex.reduce((a, b) => a + b, 0);
  return active.map(([id], j) => ({ id, score: ex[j] / z })).sort((a, b) => b.score - a.score);
}


// ---------- matching against the user's own plants ----------
// Her photos share a lot of background (same shelf, tray, several plants per picture), so raw cosine
// similarity between *different* plants is already ~0.85. Subtracting the mean reference embedding
// removes that shared "houseplant photo" component; calibrated on augmented copies of her photos
// (tools/ / README): score ≥ MATCH_MIN with margin ≥ MATCH_MARGIN was correct in 98 % of cases.
export const MATCH_MIN = 0.5;
export const MATCH_MARGIN = 0.05;

let centerPromise;

function loadMatchCenter() {
  if (!centerPromise) {
    centerPromise = getJSON(new URL('../data/match-center.json', import.meta.url)).then(({ vector }) => {
      if (!Array.isArray(vector) || vector.length !== 512 ||
          !vector.every((x) => Number.isFinite(x) && Math.abs(x) <= 1)) throw new Error('Ungültiger Vergleichsvektor');
      return Float32Array.from(vector);
    });
    centerPromise.catch(() => { centerPromise = undefined; });
  }
  return centerPromise;
}

function centered(v, center) {
  if (v.length !== center.length) return null;
  const norm = Math.hypot(...v);
  if (!norm || !Number.isFinite(norm)) return null;
  const out = Float32Array.from(v, (x, k) => x / norm - center[k]);
  return out.some((x) => x !== 0) ? normalize(out) : null;
}

/**
 * Rank the user's own plants by similarity to `img` (unit embedding).
 * `plants`: [{uid, refs: [vec, ...]}]. Returns [{uid, score}] best first and whether the best is confident.
 */
export function rankOwnPlants(img, plants, center) {
  const q = centered(img, center);
  const ranked = [];
  if (!q) return { ranked, confident: false };
  for (const { uid, refs } of plants) {
    let score = -Infinity;
    for (const ref of refs) {
      const r = centered(ref, center);
      if (r) score = Math.max(score, dot(r, q));
    }
    if (score !== -Infinity) ranked.push({ uid, score: Math.max(-1, Math.min(1, score)) });
  }
  ranked.sort((a, b) => b.score - a.score);
  const [first, second] = ranked;
  const confident = !!first && first.score >= MATCH_MIN && first.score - (second ? second.score : -1) >= MATCH_MARGIN;
  return { ranked, confident };
}

export async function matchOwnPlants(img, plants) {
  // A transient fetch error can be retried. Raw cosine still provides suggestions,
  // but confidence thresholds were calibrated only with the frozen center.
  const center = await loadMatchCenter().catch(() => null);
  if (center) return rankOwnPlants(img, plants, center);
  const { ranked } = rankOwnPlants(img, plants, new Float32Array(512));
  return { ranked, confident: false };
}
