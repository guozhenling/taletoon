"""Server-rendered image generation page: ``/images/generate/view``."""

from html import escape

from taletoon.api.ui.layout import render_app_shell
from taletoon.image_generation.schemas import DEFAULT_TIMEOUT_SECONDS

_IMAGE_GENERATION_JS = r"""
(function () {
  function q(sel){ return document.querySelector(sel); }
  function esc(s){ return String(s == null ? "" : s).replace(/[&<>"']/g, function(c){ return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]; }); }

  const form = q("[data-image-generation-form]");
  if (!form) return;
  const result = q("[data-image-result]");
  const error = q("[data-image-error]");
  const submit = q("[data-image-submit]");
  const upload = q("#image-reference");
  const uploadName = q("[data-upload-name]");
  const modeInputs = Array.from(document.querySelectorAll('input[name="mode"]'));

  function currentMode(){
    const checked = modeInputs.find(function(input){ return input.checked; });
    return checked ? checked.value : "text";
  }

  function syncMode(){
    const mode = currentMode();
    const needsImage = mode !== "text";
    upload.disabled = !needsImage;
    upload.closest("label").classList.toggle("muted", !needsImage);
    if (!needsImage) {
      upload.value = "";
      uploadName.textContent = "文生图模式不需要参考图";
    } else if (!upload.files.length) {
      uploadName.textContent = "请选择 PNG/JPG/WEBP 参考图";
    }
  }

  modeInputs.forEach(function(input){ input.addEventListener("change", syncMode); });
  upload.addEventListener("change", function(){
    uploadName.textContent = upload.files.length ? upload.files[0].name : "请选择 PNG/JPG/WEBP 参考图";
  });

  form.addEventListener("submit", async function(event){
    event.preventDefault();
    error.textContent = "";
    result.innerHTML = '<p class="muted">正在生成图片，可能需要 1-5 分钟...</p>';
    submit.disabled = true;
    const fd = new FormData(form);
    if (currentMode() === "text") {
      fd.delete("image");
    }
    try {
      const res = await fetch("/images/generate", { method: "POST", body: fd });
      const data = await res.json().catch(function(){ return {}; });
      if (!res.ok) {
        throw new Error(data.detail || ("生成失败：" + res.status));
      }
      const images = data.images || [];
      if (!images.length) {
        result.innerHTML = '<p class="muted">接口没有返回图片。</p>';
        return;
      }
      result.innerHTML = images.map(function(image){
        const preview = esc(image.download_url);
        const download = preview + "?download=1";
        return (
          '<figure class="generated-image">' +
          '<img src="' + preview + '" alt="Generated image preview" />' +
          '<figcaption>' +
          '<strong>' + esc(image.filename) + '</strong>' +
          '<span class="muted">' + esc(image.mode) + ' · ' + esc(image.model) + ' · ' + esc(image.size) + '</span>' +
          '<a class="btn primary" href="' + download + '">下载图片</a>' +
          '</figcaption>' +
          '</figure>'
        );
      }).join("");
    } catch (err) {
      error.textContent = err.message || String(err);
      result.innerHTML = '<p class="muted">调整提示词或稍后重试。</p>';
    } finally {
      submit.disabled = false;
    }
  });

  syncMode();
})();
"""


def render_image_generation_page(payload: dict) -> str:
    options = "".join(
        f'<option value="{escape(name)}"{" selected" if index == 0 else ""}>{escape(name)}</option>'
        for index, name in enumerate(payload["models"])
    )
    body = f"""
    <style>
      .image-generation-layout {{
        align-items: start;
      }}
      .image-mode {{
        justify-self: start;
        margin-bottom: 0;
      }}
      .image-mode .tab {{
        display: inline-flex;
        align-items: center;
        gap: 6px;
        letter-spacing: 0;
      }}
      .image-mode .tab input {{
        width: 14px;
        height: 14px;
        min-height: 0;
        margin: 0;
      }}
      .image-mode .tab:has(input:checked) {{
        background: var(--surface);
        color: var(--ink);
        box-shadow: var(--shadow-card);
      }}
      .image-options {{
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
        gap: var(--space-3);
      }}
      .image-generation-result {{
        min-width: 0;
        overflow: hidden;
      }}
      .image-preview-list {{
        display: grid;
        gap: 14px;
      }}
      .generated-image {{
        margin: 0;
        display: grid;
        gap: 12px;
        min-width: 0;
      }}
      .generated-image img {{
        display: block;
        width: 100%;
        max-width: 100%;
        max-height: min(68vh, 760px);
        object-fit: contain;
        border-radius: 10px;
        border: 1px solid var(--line);
        background: var(--surface-sunken);
      }}
      .generated-image figcaption {{
        display: grid;
        grid-template-columns: minmax(0, 1fr) auto;
        gap: 8px 12px;
        align-items: center;
      }}
      .generated-image figcaption strong {{
        min-width: 0;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }}
      .generated-image figcaption .muted {{
        min-width: 0;
        overflow-wrap: anywhere;
      }}
      .generated-image figcaption .btn {{
        grid-row: 1 / span 2;
        grid-column: 2;
        white-space: nowrap;
      }}
      @media (max-width: 760px) {{
        .generated-image img {{
          max-height: 72vh;
        }}
        .generated-image figcaption {{
          grid-template-columns: 1fr;
        }}
        .generated-image figcaption .btn {{
          grid-row: auto;
          grid-column: auto;
          width: 100%;
        }}
      }}
    </style>
    <section class="grid-2 image-generation-layout">
      <section class="panel">
        <h2>生成设置</h2>
        <form class="stacked-form" data-image-generation-form enctype="multipart/form-data">
          <div class="tabs image-mode" role="radiogroup" aria-label="生成模式">
            <label class="tab"><input type="radio" name="mode" value="text" checked /> 文生图</label>
            <label class="tab"><input type="radio" name="mode" value="image" /> 图生图</label>
            <label class="tab"><input type="radio" name="mode" value="image_text" /> 图+文生图</label>
          </div>
          <label>提示词
            <textarea name="prompt" rows="9" placeholder="描述你想生成的画面、风格、构图和细节。"></textarea>
          </label>
          <label>参考图
            <input id="image-reference" type="file" name="image" accept=".png,.jpg,.jpeg,.webp,image/png,image/jpeg,image/webp" />
            <span class="muted" data-upload-name>文生图模式不需要参考图</span>
          </label>
          <label>图片模型
            <select name="model">{options}</select>
          </label>
          <div class="image-options">
            <label>尺寸
              <select name="size">
                <option value="1024x1024" selected>1024x1024（1:1）</option>
                <option value="2048x1152">2048x1152（16:9）</option>
                <option value="1152x2048">1152x2048（9:16）</option>
                <option value="1792x1024">1792x1024（7:4）</option>
                <option value="1024x1792">1024x1792（4:7）</option>
              </select>
            </label>
            <label>超时（秒）
              <input type="number" name="timeout" min="1" max="600" value="{DEFAULT_TIMEOUT_SECONDS}" />
            </label>
          </div>
          <div class="field-error" data-image-error></div>
          <div class="submit-row">
            <button type="submit" class="primary btn" data-image-submit>开始生成</button>
            <span class="status-badge">结果保存到 outputs/generated-images</span>
          </div>
        </form>
      </section>
      <section class="panel image-generation-result">
        <h2>结果预览</h2>
        <div class="image-preview-list" data-image-result>
          <p class="muted">生成完成后会在这里显示预览和下载按钮。</p>
          <a class="btn primary" href="#" aria-disabled="true">下载图片</a>
        </div>
      </section>
    </section>
    """
    return render_app_shell(
        active="image_generation",
        title="图片生成",
        subtitle="选择模型生成单张图片，支持文生图、图生图和图文生成。",
        body_html=body,
        payload=payload,
        extra_js=_IMAGE_GENERATION_JS,
    )
