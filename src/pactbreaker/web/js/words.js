// words.js — the notes of a model name lands and players by number; a reader knows them by name.
// Pure. Only forms that cannot mean anything else are changed: a plain number may be a number of armies.

const escape = (text) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
const NOT_ARMIES = "(?![\\d.,]*\\d|\\s*%|\\s*[-–]?\\s*(?:\\w+\\s+)?(?:arm(?:y|ies)|defenders?|free|new|vs)\\b)";

/** lands: [{id, name}], players: [{seat, name}] */
export function withNames(text, lands, players) {
  let out = String(text ?? "");
  const land = new Map((Array.isArray(lands) ? lands : []).filter((t) => t && Number.isInteger(t.id) && t.name).map((t) => [t.id, String(t.name)]));
  const player = new Map((Array.isArray(players) ? players : []).filter((p) => p && Number.isInteger(p.seat) && p.name).map((p) => [p.seat, String(p.name)]));
  for (const [id, name] of land) {
    const n = escape(name);
    const word = `(?<![\\p{L}\\d])(${n})`;
    out = out
      .replace(new RegExp(`${word} \\(${id}\\)`, "giu"), "$1") // Oak (4)
      .replace(new RegExp(`${word} \\(${id}, `, "giu"), "$1 (") // Oak (4, two defenders)
      .replace(new RegExp(`(?<![\\d.])${id} \\(${n}\\)`, "giu"), () => name) // 4 (Oak)
      .replace(new RegExp(`${word} ${id}${NOT_ARMIES}`, "giu"), "$1"); // Oak 4
  }
  for (const [seat, name] of player) out = out.replace(new RegExp(`${escape(name)} \\(seat ${seat}\\)`, "gu"), () => name);
  return out
    .replace(/\bseat (\d+)\b/gi, (all, n) => player.get(Number(n)) ?? all)
    .replace(/\bterritory (\d+)\b/gi, (all, n) => land.get(Number(n)) ?? all)
    .replace(/(?<![\d.])(\d+)\s*(?:->|→)\s*(\d+)(?![\d.]*\d)/g, (all, a, b) => (land.has(Number(a)) && land.has(Number(b)) ? `${land.get(Number(a))} → ${land.get(Number(b))}` : all))
    .replace(new RegExp(`\\b(attack(?:s|ing)?) (\\d+) from (\\d+)\\b${NOT_ARMIES}`, "gi"),
      (all, verb, a, b) => (land.has(Number(a)) && land.has(Number(b)) ? `${verb} ${land.get(Number(a))} from ${land.get(Number(b))}` : all));
}

/** The name of a model; two with the same name also show the model, or else the address. */
export function modelLabel(model, all) {
  const twins = all.filter((other) => other.id !== model.id && other.name === model.name);
  if (!twins.length) return model.name;
  return `${model.name}, ${twins.some((other) => other.model === model.model) ? model.url : model.model}`;
}

/** A sentence for whoever sends a link that opens only on this very computer, else null. */
export function linkWarning(host = location.hostname) {
  return /^(localhost|127\.[\d.]+|\[?::1\]?)$/i.test(host)
    ? "This link works only on this computer. For friends on other devices, open the game with this computer's address in your network, then send the link from there."
    : null;
}
