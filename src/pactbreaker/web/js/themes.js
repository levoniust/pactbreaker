const KEY = "pactbreaker-theme";

const REGION_TINTS_DARK = ["#38bdf8", "#fb923c", "#f472b6", "#a3e635", "#a78bfa", "#facc15"];
const REGION_TINTS_LIGHT = ["#0369a1", "#c2410c", "#be185d", "#4d7c0f", "#6d28d9", "#a16207"];

export const THEMES = {
  grid: {
    id: "grid",
    title: "Grid",
    css: {
      "--bg": "#000000",
      "--panel": "#05070d",
      "--text": "#e8f6ff",
      "--dim": "#7fb6cc",
      "--line": "#22d3ee",
      "--accent": "#22d3ee",
      "--accent-2": "#fb923c",
      "--font": "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace",
      "--region-0": REGION_TINTS_DARK[0],
      "--region-1": REGION_TINTS_DARK[1],
      "--region-2": REGION_TINTS_DARK[2],
      "--region-3": REGION_TINTS_DARK[3],
      "--region-4": REGION_TINTS_DARK[4],
      "--region-5": REGION_TINTS_DARK[5],
    },
    seatColours: ["#22d3ee", "#fb923c", "#f472b6", "#a3e635", "#c4b5fd", "#fde047"],
    seatNames: ["Cyan", "Orange", "Pink", "Lime", "Violet", "Yellow"],
    armiesWord: "armies",
    landWord: "lands",
    pactWord: "pacts",
    line: { width: 2.2, glow: 9, dash: "7 5", corner: "round" },
  },
  space: {
    id: "space",
    title: "Space",
    css: {
      "--bg": "#030711",
      "--panel": "#08101f",
      "--text": "#eef2ff",
      "--dim": "#93a5c9",
      "--line": "#818cf8",
      "--accent": "#818cf8",
      "--accent-2": "#f0abfc",
      "--font": "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace",
      "--region-0": "#38bdf8",
      "--region-1": "#f0abfc",
      "--region-2": "#34d399",
      "--region-3": "#fbbf24",
      "--region-4": "#818cf8",
      "--region-5": "#fb7185",
    },
    seatColours: ["#38bdf8", "#f0abfc", "#34d399", "#fbbf24", "#a5b4fc", "#fb7185"],
    seatNames: ["Azure", "Fuchsia", "Mint", "Amber", "Periwinkle", "Rose"],
    armiesWord: "ships",
    landWord: "systems",
    pactWord: "accords",
    line: { width: 1.7, glow: 12, dash: "10 6", corner: "round" },
  },
  medieval: {
    id: "medieval",
    title: "Medieval",
    css: {
      "--bg": "#120d08",
      "--panel": "#1d150c",
      "--text": "#f3e9d2",
      "--dim": "#c2a97e",
      "--line": "#d4af37",
      "--accent": "#d4af37",
      "--accent-2": "#e07a3f",
      "--font": "Georgia, 'Times New Roman', serif",
      "--region-0": "#e0b34f",
      "--region-1": "#d97b4f",
      "--region-2": "#9ecb6e",
      "--region-3": "#7fb6c9",
      "--region-4": "#c9a0dc",
      "--region-5": "#e88a9a",
    },
    seatColours: ["#f0c75e", "#e07a3f", "#9ecb6e", "#7fb6c9", "#c9a0dc", "#e88a9a"],
    seatNames: ["Gold", "Ember", "Leaf", "River", "Violet", "Rose"],
    armiesWord: "soldiers",
    landWord: "provinces",
    pactWord: "treaties",
    line: { width: 2.6, glow: 6, dash: "6 4", corner: "miter" },
  },
  plain: {
    id: "plain",
    title: "Plain",
    css: {
      "--bg": "#101418",
      "--panel": "#171d23",
      "--text": "#f2f5f7",
      "--dim": "#aab6bf",
      "--line": "#9fb3c8",
      "--accent": "#4da3ff",
      "--accent-2": "#ffa64d",
      "--font": systemFontStack(),
      "--region-0": "#4da3ff",
      "--region-1": "#ffa64d",
      "--region-2": "#ff7ad9",
      "--region-3": "#8be26a",
      "--region-4": "#b49bff",
      "--region-5": "#ffe14d",
    },
    seatColours: ["#4da3ff", "#ffa64d", "#ff7ad9", "#8be26a", "#b49bff", "#ffe14d"],
    seatNames: ["Blue", "Orange", "Pink", "Green", "Purple", "Yellow"],
    armiesWord: "armies",
    landWord: "lands",
    pactWord: "pacts",
    line: { width: 2, glow: 4, dash: "5 4", corner: "round" },
  },
  light: {
    id: "light",
    title: "Light",
    css: {
      "--bg": "#f7f4ec",
      "--panel": "#ffffff",
      "--text": "#1c2430",
      "--dim": "#4a5568",
      "--line": "#2f6f8f",
      "--accent": "#0e7490",
      "--accent-2": "#c2410c",
      "--font": systemFontStack(),
      "--region-0": "#0369a1",
      "--region-1": "#c2410c",
      "--region-2": "#be185d",
      "--region-3": "#4d7c0f",
      "--region-4": "#6d28d9",
      "--region-5": "#946200",
    },
    seatColours: ["#0e7490", "#c2410c", "#be185d", "#4d7c0f", "#6d28d9", "#946200"],
    seatNames: ["Teal", "Rust", "Magenta", "Olive", "Purple", "Gold"],
    armiesWord: "armies",
    landWord: "lands",
    pactWord: "pacts",
    line: { width: 2.2, glow: 0, dash: "6 4", corner: "round" },
  },
};

// the same meaning in every look; darker on a light page so that they stay readable
const SIGNALS = { "--good": ["#8be28b", "#2f6b12"], "--warn": ["#ffa94d", "#9a4a00"], "--danger": ["#ff7a8a", "#b0122b"] };

export const DEFAULT_THEME = "grid";

function systemFontStack() {
  return "system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif";
}

export function resolveTheme(theme) {
  if (typeof theme === "string") {
    return THEMES[theme] || THEMES[DEFAULT_THEME];
  }
  if (theme && typeof theme === "object" && typeof theme.id === "string" && THEMES[theme.id]) {
    return THEMES[theme.id];
  }
  if (theme && typeof theme === "object" && Array.isArray(theme.seatColours) && Array.isArray(theme.seatNames)) {
    const base = THEMES[DEFAULT_THEME];
    return {
      ...base,
      ...theme,
      css: { ...base.css, ...(theme.css || {}) },
      line: { ...base.line, ...(theme.line || {}) },
    };
  }
  return THEMES[DEFAULT_THEME];
}

export function current() {
  try {
    const saved = globalThis.localStorage?.getItem(KEY);
    if (typeof saved === "string" && THEMES[saved]) return saved;
  } catch {
    return DEFAULT_THEME;
  }
  return DEFAULT_THEME;
}

export function applyTheme(id) {
  const theme = resolveTheme(id);
  try {
    const root = globalThis.document?.documentElement;
    if (root) {
      for (const [key, value] of Object.entries(theme.css)) {
        root.style.setProperty(key, value);
      }
      theme.seatColours.forEach((colour, seat) => root.style.setProperty("--seat" + seat, colour));
      for (const [key, [dark, light]] of Object.entries(SIGNALS)) root.style.setProperty(key, theme.id === "light" ? light : dark);
      root.style.setProperty("--panel-2", `color-mix(in srgb, ${theme.css["--panel"]} 88%, ${theme.css["--accent"]})`);
      root.style.setProperty("--glow", theme.line.glow ? `0 0 8px color-mix(in srgb, ${theme.css["--accent"]} 55%, transparent)` : "none");
      root.dataset.theme = theme.id;
    }
    globalThis.localStorage?.setItem(KEY, theme.id);
  } catch {
    return theme.id;
  }
  return theme.id;
}
