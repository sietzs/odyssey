export type AppearanceSettings = {
  uiFont: "system" | "gothic" | "serif" | "mono" | "malgun" | "dotum" | "gulim" | "batang" | "segoe" | "arial";
  uiFontSize: number;
  uiColor: string;
  editorFont: "redhat" | "cascadia" | "consolas" | "d2coding" | "jetbrains" | "courier" | "lucida";
  editorFontSize: number;
  editorColor: string;
};

export const defaultAppearance: AppearanceSettings = {
  uiFont: "system",
  uiFontSize: 13,
  uiColor: "#eef4f1",
  editorFont: "redhat",
  editorFontSize: 13,
  editorColor: "#dce6e3",
};

const windowsCode = 'Consolas, "Cascadia Code", "Malgun Gothic", monospace';
const redHatMono = '"Red Hat Mono", "Malgun Gothic", "맑은 고딕", "Noto Sans KR", monospace';

export const programFontStacks = {
  system: {
    label: "Red Hat Mono (기본)",
    ui: redHatMono,
    code: redHatMono,
  },
  gothic: {
    label: "기본 고딕",
    ui: '"Pretendard Variable", Pretendard, "Noto Sans KR", "Segoe UI", Arial, sans-serif',
    code: '"Cascadia Code", "SFMono-Regular", Consolas, monospace',
  },
  serif: {
    label: "명조",
    ui: '"Noto Serif KR", "Malgun Myeongjo", Georgia, serif',
    code: '"Noto Serif KR", "Malgun Myeongjo", Georgia, serif',
  },
  mono: {
    label: "모노스페이스",
    ui: '"Cascadia Code", D2Coding, Consolas, monospace',
    code: '"Cascadia Code", D2Coding, Consolas, monospace',
  },
  malgun: { label: "맑은 고딕", ui: '"Malgun Gothic", "맑은 고딕", "Segoe UI", sans-serif', code: windowsCode },
  dotum: { label: "돋움", ui: 'Dotum, "돋움", "Malgun Gothic", sans-serif', code: windowsCode },
  gulim: { label: "굴림", ui: 'Gulim, "굴림", "Malgun Gothic", sans-serif', code: windowsCode },
  batang: { label: "바탕", ui: 'Batang, "바탕", "Noto Serif KR", serif', code: windowsCode },
  segoe: { label: "Segoe UI", ui: '"Segoe UI", "Malgun Gothic", sans-serif', code: windowsCode },
  arial: { label: "Arial", ui: 'Arial, "Malgun Gothic", sans-serif', code: windowsCode },
} satisfies Record<AppearanceSettings["uiFont"], { label: string; ui: string; code: string }>;

export const editorFontStacks: Record<AppearanceSettings["editorFont"], string> = {
  redhat: redHatMono,
  cascadia: '"Cascadia Code", "SFMono-Regular", Consolas, monospace',
  consolas: 'Consolas, "SFMono-Regular", monospace',
  d2coding: 'D2Coding, "Cascadia Code", Consolas, monospace',
  jetbrains: '"JetBrains Mono", "Cascadia Code", Consolas, monospace',
  courier: '"Courier New", "Malgun Gothic", monospace',
  lucida: '"Lucida Console", "Malgun Gothic", monospace',
};

const color = (value: unknown, fallback: string) => typeof value === "string" && /^#[0-9a-f]{6}$/i.test(value) ? value : fallback;
const size = (value: unknown, fallback: number, minimum: number, maximum: number) => Math.max(minimum, Math.min(maximum, Number(value) || fallback));

export function readAppearance(): AppearanceSettings {
  try {
    const stored = JSON.parse(localStorage.getItem("odyssey.appearance") ?? "{}") as Partial<AppearanceSettings>;
    return {
      uiFont: stored.uiFont && stored.uiFont in programFontStacks ? stored.uiFont : defaultAppearance.uiFont,
      uiFontSize: size(stored.uiFontSize, defaultAppearance.uiFontSize, 11, 17),
      uiColor: color(stored.uiColor, defaultAppearance.uiColor),
      editorFont: stored.editorFont && stored.editorFont in editorFontStacks ? stored.editorFont : defaultAppearance.editorFont,
      editorFontSize: size(stored.editorFontSize, defaultAppearance.editorFontSize, 10, 22),
      editorColor: color(stored.editorColor, defaultAppearance.editorColor),
    };
  } catch {
    return defaultAppearance;
  }
}
