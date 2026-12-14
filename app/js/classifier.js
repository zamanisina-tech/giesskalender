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

function decodePrototypes(p) {
  const bin = atob(p.data);
  const q = new Int8Array(bin.length);
  for (let i = 0; i < bin.length; i++) q[i] = (bin.charCodeAt(i) << 24) >> 24;
  const vecs = [];
  for (let i = 0; i < p.labels.length; i++) {
    const v = new Float32Array(p.dim);
    for (let k = 0; k < p.dim; k++) v[k] = q[i * p.dim + k] / p.scale;
    vecs.push(v);
  }
  return { labels: p.labels, vecs };
}

/** Loads model + precomputed embeddings. `base` = app root URL. */
export function loadClassifier(base = new URL('../', import.meta.url).href) {
  if (!ready) {
    ready = (async () => {
      configure(base);
      const [processor, model, text, protos] = await Promise.all([
        AutoProcessor.from_pretrained(MODEL_ID),
        CLIPVisionModelWithProjection.from_pretrained(MODEL_ID, { dtype: 'q8', device: 'wasm' }),
        getJSON(new URL('data/text-embeddings.json', base)),
        getJSON(new URL('data/prototypes.json', base)).catch(() => ({ labels: [], data: '', dim: 512, scale: 127 })),
      ]);
      return { processor, model, text, protos: decodePrototypes(protos) };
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
    try { c.protos = decodePrototypes(await getJSON(new URL('../data/prototypes.json', import.meta.url))); } catch { /* text-only */ }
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
