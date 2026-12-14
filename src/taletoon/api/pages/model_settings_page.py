"""Settings page: ``/settings/models/view``.

One source of configuration: ``.env``. The page shows every setting as it is
in effect and where it comes from, lists values the old settings page saved
(they no longer apply), and checks each provider with one tiny real request
(``POST /settings/models/check``). Keys are never shown, only "set" or
"not set".
"""

from html import escape

from taletoon.api.ui.layout import render_app_shell
from taletoon.model_settings.service import effective_configuration, legacy_saved_settings


def _group(group: dict) -> str:
    rows = "".join(
        "<tr>"
        f"<td>{escape(field['label'])}</td>"
        f"<td data-i18n-skip><code>{escape(field['value'])}</code></td>"
        f'<td class="muted" data-i18n-skip>{escape(field["source"])}</td>'
        "</tr>"
        for field in group["fields"]
    )
    return (
        f'<section class="panel" data-config-group="{escape(group["kind"])}"><h2>{escape(group["label"])}</h2>'
        '<table class="data-table"><thead><tr><th>设置项</th><th>当前值</th><th>来源</th></tr></thead>'
        f"<tbody>{rows}</tbody></table></section>"
    )


def _legacy(notes: list[str]) -> str:
    if not notes:
        return ""
    items = "".join(f"<li data-i18n-skip>{escape(note)}</li>" for note in notes)
    return (
        '<section class="panel" data-legacy-settings><h2>旧设置页保存的值已不再生效</h2>'
        '<p class="muted">现在所有设置都写在 .env 里。如果要保留下面这些值，请把它们写进 .env，然后点「检查连接」。</p>'
        f"<ul>{items}</ul></section>"
    )


_CHECK_PANEL = (
    '<section class="panel" data-check-panel><h2>检查连接</h2>'
    '<p class="muted">对文本、图片、配音、多模态各发一次极小的真实请求（图片只读取模型列表，不生成图片，几乎不花钱），'
    "告诉你哪项能用、哪项不能用以及怎么改。新建制作前也会自动做一遍。</p>"
    '<div class="submit-row"><button type="button" class="btn primary" data-check-run>检查连接</button>'
    '<span class="muted" data-check-status></span></div>'
    '<ul class="check-list" data-check-results></ul></section>'
)

_HOW_TO = (
    '<section class="panel"><h2>怎么修改设置</h2>'
    '<p class="muted">打开项目目录里的 .env 文件，改对应的一行，保存。大多数设置在下一步开始时就会生效，不用重启服务。'
    "密钥只写在 .env 里，页面上不会显示。</p></section>"
)

_CHECK_JS = r"""
(function () {
  var run = document.querySelector('[data-check-run]');
  var list = document.querySelector('[data-check-results]');
  var status = document.querySelector('[data-check-status]');
  if (!run) return;
  var L = function (zh, en) { return (document.documentElement.dataset.lang === 'zh') ? zh : en; };
  var MARK = { ok: '✓', warn: '!', fail: '✕' };
  run.addEventListener('click', function () {
    run.disabled = true;
    status.textContent = L('检查中…', 'Checking…');
    list.innerHTML = '';
    fetch('/settings/models/check', { method: 'POST' })
      .then(function (r) { return r.json(); })
      .then(function (body) {
        status.textContent = body.ready ? L('可以开始制作', 'Ready to produce') : L('还有必须修好的项', 'Some required items need fixing');
        (body.checks || []).forEach(function (item) {
          var li = document.createElement('li');
          li.className = 'check-item is-' + item.status;
          li.setAttribute('data-i18n-skip', '');
          var head = document.createElement('strong');
          head.textContent = MARK[item.status] + ' ' + L(item.label, item.label_en) + (item.required ? '' : L('（可选）', ' (optional)'));
          var msg = document.createElement('div');
          msg.textContent = item.message;
          li.appendChild(head); li.appendChild(msg);
          if (item.fix) { var fix = document.createElement('div'); fix.className = 'muted'; fix.textContent = item.fix; li.appendChild(fix); }
          list.appendChild(li);
        });
      })
      .catch(function () { status.textContent = L('检查没能完成，请稍后再试', 'The check could not run; try again'); })
      .finally(function () { run.disabled = false; });
  });
})();
"""

_CHECK_CSS = """
<style>
.check-list { list-style: none; padding: 0; margin: var(--space-4) 0 0; display: grid; gap: var(--space-2); }
.check-item { padding: var(--space-3); border-radius: var(--radius-sm); border: 1px solid var(--border); display: grid; gap: 2px; }
.check-item.is-ok strong { color: var(--success); }
.check-item.is-warn strong { color: var(--warning); }
.check-item.is-fail { border-color: var(--danger); }
.check-item.is-fail strong { color: var(--danger); }
.config-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(440px, 1fr)); gap: var(--space-4); margin-top: var(--space-4); }
.config-grid .panel { min-width: 0; }
.config-grid td:first-child { white-space: nowrap; color: var(--ink); }
.config-grid code { word-break: break-all; }
[data-check-panel] + .config-grid, .config-grid + .panel { margin-top: var(--space-4); }
</style>
"""


def render_model_settings_page(payload: dict) -> str:
    groups = "".join(_group(group) for group in effective_configuration())
    body = (
        _CHECK_CSS
        + _CHECK_PANEL
        + _legacy(legacy_saved_settings())
        + f'<div class="config-grid">{groups}</div>'
        + _HOW_TO
    )
    return render_app_shell(
        active="model_settings",
        title="设置",
        subtitle="当前生效的模型配置，以及一键检查连接。",
        body_html=body,
        payload=payload,
        extra_js=_CHECK_JS,
    )
