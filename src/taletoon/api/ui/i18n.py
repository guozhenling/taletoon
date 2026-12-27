"""English / Chinese UI switch.

The pages are authored in Chinese, the source locale. English, the default
UI language, is applied in the browser by a small dictionary-driven
translator. It rewrites text nodes and the ``placeholder`` / ``title`` /
``aria-label`` attributes, and a ``MutationObserver`` covers content that page
scripts render later.

Why the browser and not the server? Most of the copy lives in page scripts
that build markup at runtime, so a server-only pass would miss it. Rewriting
whole text nodes against an exact-match dictionary also cannot corrupt user
content: a story titled "故事库" only changes if its whole node is exactly
that string.

Matching rules (``translate`` below mirrors the JS ``tr`` function):

1. Exact match on the trimmed text.
2. A pattern such as ``第 {0} 页`` → ``Page {0}``, whose captures are
   translated recursively.
3. Text split on `` · `` or a full-width colon, each part translated.

``tests/test_ui_i18n.py`` renders every page and fails when a static
Chinese string has no English translation.
"""

from __future__ import annotations

from functools import lru_cache
import json
import re

from taletoon.api.ui.i18n_en import EN, EN_PATTERNS

LANG_STORAGE_KEY = "wb-lang"
DEFAULT_LANG = "en"

_CJK = re.compile(r"[㐀-鿿]")


def has_cjk(text: str) -> bool:
    return bool(_CJK.search(text or ""))


@lru_cache(maxsize=1)
def _compiled_patterns() -> list[tuple[re.Pattern[str], str]]:
    compiled: list[tuple[re.Pattern[str], str]] = []
    for source, target in EN_PATTERNS:
        parts = re.split(r"(\{\d\})", source)
        regex = "".join("(.+?)" if re.fullmatch(r"\{\d\}", p) else re.escape(p) for p in parts)
        compiled.append((re.compile("^" + regex + "$"), target))
    return compiled


def translate(text: str, _depth: int = 0) -> str | None:
    """Return the English for ``text``, or ``None`` when nothing matches."""
    core = text.strip()
    if not core or not has_cjk(core):
        return None
    hit = EN.get(core)
    if hit is None:
        hit = _translate_pattern(core, _depth)
    if hit is None and _depth < 3:
        hit = _translate_segments(core, _depth)
    if hit is None:
        return None
    if core.endswith("：") and not hit.endswith(" "):
        hit += " "  # a label followed by a value in the next node
    return text.replace(core, hit, 1)


def _translate_pattern(core: str, depth: int) -> str | None:
    for regex, target in _compiled_patterns():
        match = regex.match(core)
        if not match:
            continue
        groups = [(translate(g, depth + 1) or g).strip() for g in match.groups()]
        return re.sub(r"\{(\d)\}", lambda m, found=groups: found[int(m.group(1))], target)
    return None


# (separator regex, joiner) tried in order; empty pieces keep leading or
# trailing separators, e.g. "· 当前视觉版本：" → "· Current visual version:".
_SEGMENT_SEPARATORS: list[tuple[str, str]] = [
    (r"\s*·\s*", " · "),
    ("：", ": "),
    ("；", "; "),
    ("，", ", "),
    ("。", ". "),
    ("、", ", "),
    (r"\s*/\s+", " / "),
]


def _translate_segments(core: str, depth: int) -> str | None:
    for sep, joiner in _SEGMENT_SEPARATORS:
        pieces = re.split(sep, core)
        if len(pieces) < 2:
            continue
        out: list[str] = []
        for piece in pieces:
            if not has_cjk(piece):
                out.append(piece.strip())
                continue
            hit = translate(piece, depth + 1)
            if hit is None:
                return None
            out.append(hit.strip())
        return joiner.join(out).strip()
    return None


def i18n_bootstrap_json() -> str:
    """The dictionary as JSON, embedded once per page for the browser translator."""
    payload = {"en": EN, "patterns": EN_PATTERNS}
    return json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")


# Runs in <head>: pick the language before first paint so English pages do not
# flash Chinese copy. The body stays hidden (see styles.py) until the
# translator marks the document ready, with a timeout as a safety net.
I18N_HEAD_JS = r"""
(function(){
  var lang = "en";
  try { var saved = localStorage.getItem("wb-lang"); if (saved === "zh" || saved === "en") lang = saved; } catch (e) {}
  var root = document.documentElement;
  root.lang = lang === "zh" ? "zh-CN" : "en";
  root.dataset.lang = lang;
  if (lang === "zh") root.dataset.i18nReady = "1";
  // Content with both titles (e.g. a story's title_zh / title_en) shows the
  // one that matches the interface language.
  window.UI_LANG = lang;
  window.localizedTitle = function (zh, en) { return lang === "en" && en ? en : (zh || en || ""); };
  setTimeout(function(){ root.dataset.i18nReady = "1"; }, 1500);
})();
"""

I18N_JS = r"""
(function(){
  var root = document.documentElement;
  var data = window.__I18N__ || { en: {}, patterns: [] };
  var lang = root.dataset.lang || "en";
  var CJK = /[㐀-鿿]/;
  var SKIP = { SCRIPT: 1, STYLE: 1, PRE: 1, CODE: 1, TEXTAREA: 1, NOSCRIPT: 1 };
  var patterns = (data.patterns || []).map(function(p){
    var parts = p[0].split(/(\{\d\})/);
    var src = parts.map(function(s){ return /^\{\d\}$/.test(s) ? "(.+?)" : s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"); }).join("");
    return [new RegExp("^" + src + "$"), p[1]];
  });
  var SEPS = [[/\s*·\s*/, " · "], [/：/, ": "], [/；/, "; "], [/，/, ", "], [/。/, ". "], [/、/, ", "], [/\s*\/\s+/, " / "]];
  function tr(text, depth){
    depth = depth || 0;
    var core = text.trim();
    if (!core || !CJK.test(core)) return null;
    var hit = Object.prototype.hasOwnProperty.call(data.en, core) ? data.en[core] : null;
    if (hit === null) {
      for (var i = 0; i < patterns.length; i++) {
        var m = core.match(patterns[i][0]);
        if (!m) continue;
        var groups = m.slice(1).map(function(g){ var t = tr(g, depth + 1); return (t === null ? g : t).trim(); });
        hit = patterns[i][1].replace(/\{(\d)\}/g, function(_, n){ return groups[+n]; });
        break;
      }
    }
    if (hit === null && depth < 3) {
      for (var j = 0; j < SEPS.length; j++) {
        var pieces = core.split(SEPS[j][0]);
        if (pieces.length < 2) continue;
        var ok = true;
        var out = pieces.map(function(p){
          if (!CJK.test(p)) return p.trim();
          var t = tr(p, depth + 1);
          if (t === null) ok = false;
          return (t || "").trim();
        });
        if (!ok) return null;
        hit = out.join(SEPS[j][1]).trim();
        break;
      }
    }
    if (hit === null) return null;
    if (/：$/.test(core) && !/ $/.test(hit)) hit += " ";
    return text.replace(core, function(){ return hit; });
  }
  window.T = function(text){ if (lang !== "en") return text; var t = tr(String(text)); return t === null ? text : t; };

  var ATTRS = ["placeholder", "title", "aria-label"];
  function skipped(el){
    for (var n = el; n && n.nodeType === 1; n = n.parentElement) {
      if (SKIP[n.tagName] || n.hasAttribute("data-i18n-skip")) return true;
    }
    return false;
  }
  function translateNode(node){
    if (node.nodeType === 3) {
      if (!node.parentElement || skipped(node.parentElement)) return;
      var t = tr(node.nodeValue);
      if (t !== null && t !== node.nodeValue) node.nodeValue = t;
      return;
    }
    // A textarea's text belongs to the user; its placeholder is ours.
    var isTextarea = node.tagName === "TEXTAREA" && !node.hasAttribute("data-i18n-skip");
    if (node.nodeType !== 1 || skipped(isTextarea ? node.parentElement : node)) return;
    ATTRS.forEach(function(a){
      var v = node.getAttribute(a);
      if (v) { var t = tr(v); if (t !== null && t !== v) node.setAttribute(a, t); }
    });
    if (isTextarea) return;
    if ((node.tagName === "INPUT" && (node.type === "button" || node.type === "submit")) && node.value) {
      var tv = tr(node.value); if (tv !== null) node.value = tv;
    }
    if (node.tagName === "OPTION" || node.tagName === "OPTGROUP") {
      var lab = node.getAttribute("label"); if (lab) { var tl = tr(lab); if (tl !== null) node.setAttribute("label", tl); }
    }
    for (var c = node.firstChild; c; c = c.nextSibling) translateNode(c);
  }
  function translateTitle(){ var t = tr(document.title); if (t !== null) document.title = t; }

  function start(){
    if (lang === "en") {
      translateTitle();
      translateNode(document.body);
      new MutationObserver(function(records){
        records.forEach(function(r){
          if (r.type === "characterData") translateNode(r.target);
          else if (r.type === "attributes") translateNode(r.target);
          else r.addedNodes.forEach(translateNode);
        });
      }).observe(document.body, { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ATTRS });
    }
    root.dataset.i18nReady = "1";
    document.querySelectorAll("[data-lang-choice]").forEach(function(btn){
      btn.setAttribute("aria-pressed", btn.dataset.langChoice === lang ? "true" : "false");
      btn.addEventListener("click", function(){
        try { localStorage.setItem("wb-lang", btn.dataset.langChoice); } catch (e) {}
        window.location.reload();
      });
    });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start); else start();
})();
"""
