import type { Selection } from "./components/EngineSelector";
import type { EngineInfo } from "./types";

/** "" = leave each engine's own setting; "mixed" = Chinese/English code-switching. */
export const LANGUAGES: { value: string; label: string }[] = [
  { value: "", label: "Keep each engine's setting" },
  { value: "mixed", label: "Mixed Chinese + English" },
  { value: "zh-CN", label: "Chinese (zh-CN)" },
  { value: "en-US", label: "English (en-US)" },
  { value: "ja-JP", label: "Japanese (ja-JP)" },
  { value: "ko-KR", label: "Korean (ko-KR)" },
  { value: "yue-CN", label: "Cantonese (yue-CN)" },
];

const iso2 = (locale: string) => locale.split("-")[0];

/** Translate one spoken-language choice into each engine type's own language parameters. */
export function applyLanguage(sel: Selection, eng: EngineInfo | undefined, lang: string): Selection {
  if (!eng || !lang) return { ...sel, lang };
  const p = { ...sel.params };
  const mixed = lang === "mixed";
  switch (eng.type) {
    case "speech_sdk": {
      const isMai = Boolean(p.model);
      if (mixed) {
        // multilingual engines stay multilingual; fixed-locale ones switch to continuous LID
        if (isMai) {
          // MAI without a hint rendered zh/en code-switched speech as English (MER ~80%);
          // a zh-CN hint keeps the English words and transcribes the Chinese (MER ~7%).
          p.language_mode = "fixed";
          p.locale = "zh-CN";
        } else if (p.language_mode !== "open_range") {
          p.language_mode = "candidates";
          p.candidate_locales = ["zh-CN", "en-US"];
        }
      } else if (p.language_mode !== "open_range" || isMai) {
        p.language_mode = "fixed";
        p.locale = lang;
      }
      break;
    }
    case "realtime_ws":
      p.language = mixed ? "" : iso2(lang);
      break;
    case "fast_default":
    case "fast_llm":
      p.locales = mixed ? [] : [lang];
      break;
    case "fast_mai":
      p.locale = mixed ? "" : iso2(lang);
      break;
    case "aoai_audio":
      p.language = mixed ? "" : iso2(lang);
      break;
  }
  return { ...sel, params: p, lang };
}

export function applyLanguageAll(sels: Selection[], engines: EngineInfo[], lang: string): Selection[] {
  return sels.map((s) => (s.lang === lang ? s : applyLanguage(s, engines.find((e) => e.id === s.engine_id), lang)));
}

/** Map a sample's declared language to a choice ("zh-CN" samples containing Latin words -> mixed). */
export function languageForSample(language: string, reference: string): string {
  if (language.startsWith("zh") && /[A-Za-z]{2,}/.test(reference)) return "mixed";
  return LANGUAGES.some((l) => l.value === language) ? language : "";
}
