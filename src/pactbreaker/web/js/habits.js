// habits.js — "How they play" under the Scores table: one card per model, five bars,
// plain counts behind every number, and a Compare of all models for one habit.

import { call } from "./api.js";
import { el, clear, toast } from "./ui.js";

// The five bars, in the order the task lists them; unit words for the counts.
const BARS = [
  { key: "keeps_its_word", label: "Keeps its word", unit: "pacts" },
  { key: "boldness", label: "Boldness", unit: "attacks", hint: "attacks with less than half a chance" },
  { key: "hunts_the_leader", label: "Goes after the leader", unit: "attacks", hint: "where there was a choice between rivals" },
  { key: "says_yes", label: "Says yes to offers", unit: "offers" },
  { key: "talks", label: "Talks", unit: "turns", letters: true },
];

function isObj(value) { return value !== null && typeof value === "object" && !Array.isArray(value); }

// The same friendly name as the scores table uses: bot:x → "Bot x", model|thinking|personality.
export function parseSetup(setup) {
  if (typeof setup !== "string" || !setup) return "Player";
  const parts = [];
  let current = ""; let escaped = false;
  for (const ch of setup) {
    if (escaped) { current += ch; escaped = false; }
    else if (ch === "\\") escaped = true;
    else if (ch === "|") { parts.push(current); current = ""; }
    else current += ch;
  }
  parts.push(current);
  const [model = "", thinking = "", personality = ""] = parts;
  let name = model.startsWith("bot:") ? `Bot ${model.slice(4)}` : model || "Player";
  if (thinking && thinking !== "person") name += ` · ${thinking}`;
  if (personality) name += ` · ${personality}`;
  return name;
}

function barEntry(entry, bar) {
  const numbers = isObj(entry?.numbers) ? entry.numbers : {};
  const found = isObj(numbers[bar.key]) ? numbers[bar.key] : {};
  const of = typeof found.of === "number" ? found.of : 0;
  const yes = typeof found.yes === "number" ? found.yes : 0;
  const letters = typeof found.letters === "number" ? found.letters : yes;
  const value = typeof found.value === "number" ? found.value : null;
  const enough = of >= 5;
  let numberText; let countText; let width = 0;
  if (!enough) {
    numberText = "too few to tell";
  } else if (bar.letters) {
    numberText = `${value} letters per turn`;
  } else {
    numberText = `${Math.round(value * 100)}%`;
  }
  countText = bar.letters ? `${letters} letters in ${of} turns` : `${yes} of ${of} ${bar.unit}`;
  return { value, enough, numberText, countText, width };
}

export function habitsSection() {
  const body = el("div", { class: "h-body" }, el("p", { class: "h-empty" }, "Loading how they play…"));
  const root = el("section", { class: "h-section", "aria-label": "How they play" },
    el("h2", {}, "How they play"), body);
  let destroyed = false;
  let openCompare = null; // the bar name (button) whose Compare list is open

  async function load() {
    let data;
    try {
      data = await call("GET", "/api/habits");
    } catch (error) {
      if (destroyed) return;
      toast(error?.message || "The habits could not be loaded.", "error");
      clear(body);
      body.appendChild(el("p", { class: "h-error" }, "How they play could not be loaded. The scores above are not affected."));
      return;
    }
    if (destroyed) return;
    const entries = (Array.isArray(data?.entries) ? data.entries : []).filter(isObj)
      .map((entry) => ({ ...entry, name: parseSetup(entry.setup) }));
    if (!entries.length) {
      clear(body);
      body.appendChild(el("p", { class: "h-empty" },
        "No game has been counted yet. When models and bots finish counted games, each one gets a card here: how often it keeps its word, how bold its attacks are, who it goes after, whether it says yes to offers and how much it talks."));
      return;
    }
    render(entries);
  }

  function render(entries) {
    clear(body);
    const maxTalks = Math.max(0, ...entries.map((entry) => {
      const found = barEntry(entry, BARS[4]);
      return found.enough && found.value !== null ? found.value : 0;
    }));
    const compareHost = el("div", { class: "h-compare-host" });
    const cards = entries.map((entry) => {
      const style = Array.isArray(entry.style) ? entry.style.filter((word) => typeof word === "string") : [];
      const bars = BARS.map((bar) => {
        const found = barEntry(entry, bar);
        const width = bar.letters
          ? (found.enough && found.value !== null && maxTalks > 0 ? Math.round((found.value / maxTalks) * 100) : 0)
          : (found.enough && found.value !== null ? Math.round(found.value * 100) : 0);
        const nameButton = el("button", {
          type: "button", class: "h-bar-name", "aria-expanded": "false",
          title: `Compare ${bar.label} across models`,
          onclick: (event) => toggle(bar.key, event.currentTarget),
        }, bar.label);
        return el("div", { class: "h-bar" },
          nameButton,
          el("span", { class: "h-num" }, found.numberText),
          el("div", { class: "h-track", role: "img", "aria-label": `${bar.label}: ${found.numberText}, ${found.countText}` },
            el("div", { class: "h-fill", style: `width: ${width}%` })),
          el("span", { class: "h-counts" }, found.countText),
          bar.hint ? el("span", { class: "h-hint" }, bar.hint) : null);
      });
      return el("article", { class: "h-card" },
        el("h3", {}, entry.name),
        el("p", { class: "h-games" }, `${entry.games} counted ${entry.games === 1 ? "game" : "games"}`),
        style.length ? el("p", { class: "h-words" }, ...style.map((word) => el("span", { class: "h-word" }, word))) : null,
        ...bars);
    });
    body.appendChild(el("div", { class: "h-cards" }, ...cards));

    // the panel opens right after the card it was asked from; the focus stays on the bar name
    function toggle(key, button) {
      const close = openCompare === button;
      openCompare?.setAttribute("aria-expanded", "false");
      openCompare = close ? null : button;
      clear(compareHost);
      if (close) { compareHost.remove(); return; }
      button.setAttribute("aria-expanded", "true");
      compareHost.appendChild(comparePanel(entries, BARS.find((b) => b.key === key)));
      button.closest(".h-card").after(compareHost);
      compareHost.scrollIntoView({ block: "nearest" });
    }
  }

  function comparePanel(entries, bar) {
    const rows = entries.map((entry) => ({ entry, found: barEntry(entry, bar) }));
    rows.sort((a, b) => {
      const av = a.found.enough ? a.found.value ?? -1 : -1; // too few to tell: always at the end
      const bv = b.found.enough ? b.found.value ?? -1 : -1;
      if (av !== bv) return bv - av;
      return a.entry.name.localeCompare(b.entry.name);
    });
    return el("div", { class: "h-compare", role: "region", "aria-label": `Compare ${bar.label}` },
      el("h3", {}, `Compare: ${bar.label}`),
      el("ol", { class: "h-compare-list" }, ...rows.map(({ entry, found }) => {
        let numberText;
        if (!found.enough) numberText = "too few to tell";
        else if (bar.letters) numberText = `${found.value} letters per turn`;
        else numberText = `${Math.round(found.value * 100)}%`;
        return el("li", {}, `${entry.name} — ${numberText} (${found.countText})`);
      })));
  }

  load();
  root.destroy = () => { destroyed = true; };
  return root;
}
