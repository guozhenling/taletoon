# 故障排查 · Troubleshooting

> 本文件由 `python -m taletoon.workbench.troubleshooting_doc --write` 根据
> `workbench/issue_catalog.py` 自动生成，内容与制作页上显示的说明一致。请勿手改。
>
> Generated from `workbench/issue_catalog.py`: each entry is what the production page
> shows for that kind of failure. Do not edit by hand.

制作页遇到问题时，会显示“发生了什么 / 怎么修 / 一个继续按钮”。下面按问题列出每种情况，
以及一条会触发它的典型错误信息。模型服务的错误在出错的地方就被分类（见 `provider_errors.py`），
所以页面能准确说出是哪个模型、哪类问题。

所有密钥和模型设置都只在 `.env` 里改；设置页是只读的，可以用「检查连接」逐个测试。

## 目录

- [剧本已写好，等你确认](#script_review) · The script is ready for you
- [画出来的角色和设定图不一致](#character_review_rejected) · A drawn character does not match the character sheet
- [配音模型还没有配置密钥](#model_key_missing) · The narration model has no API key
- [配音模型拒绝了请求](#model_auth) · The narration model refused the request
- [图片模型额度不足](#model_quota) · The image model is out of quota
- [多模态模型暂时限流](#model_rate_limit) · The multimodal model is rate-limiting
- [文本模型的模型名不可用](#model_unavailable_name) · The text model name is not available
- [文本模型响应超时](#model_timeout) · The text model did not answer in time
- [配音模型暂时不可用](#model_unavailable) · The narration model is down for now
- [连不上图片模型](#network) · Could not reach the image model
- [模型的回答太长，被截断了](#model_output_truncated) · The model's answer was cut off
- [故事的关键情节没讲清楚](#story_logic_unclear) · The story's key reasoning is not explained
- [多模态模型没有配置](#multimodal_missing) · The multimodal model is not set up
- [还没有设置图片尺寸](#image_canvas_missing) · The image size is not set
- [图片模型不接受这个尺寸](#image_size_rejected) · The image model does not accept this size
- [本机缺少视频处理工具](#ffmpeg_missing) · The video tool is missing
- [质量检查没有通过](#quality_gate) · A quality check did not pass
- [同一个步骤被执行了两次](#known_bug_fixed) · A step was run twice
- [这一步没能完成](#unknown) · This step did not finish

<a id="script_review"></a>
## 剧本已写好，等你确认

*The script is ready for you* · `script_review`

**典型错误信息：** `剧本已写好，等你确认：确认后才开始画角色和漫画页。`

下面是视频会读出的全部旁白、只看旁白能否看懂的检查结果，以及预计的图片数量和费用。确认后才开始画角色和漫画页（花钱的步骤）。

> Below is every line of narration the video will read, the narration-only comprehension check, and the estimated images and cost. Characters and comic pages (the paid steps) start only after you confirm.

**怎么修**

1. 读一遍旁白，看故事是否讲清楚。
2. 满意就点「确认，开始画图」；不满意就点「重新生成剧本」。

<details><summary>How to fix</summary>

1. Read the narration and check that the story makes sense.
2. If you are happy, choose “Confirm and draw”; otherwise choose “Regenerate the script”.

</details>

这一步不需要重试，按页面上的提示操作。

<a id="character_review_rejected"></a>
## 画出来的角色和设定图不一致

*A drawn character does not match the character sheet* · `character_review_rejected`

**典型错误信息：** `角色图片审核未通过：[{"panel_no": 2, "reason": "主角的头发是黑色，设定图里是棕色"}]`

审核模型逐格对比了这一页和角色设定图，第 2 格不一致：主角的头发是黑色，设定图里是棕色。系统已经按审核意见自动重画过一次，仍未通过。

> The reviewer compared each panel with the character sheets and panel 2 did not match: 主角的头发是黑色，设定图里是棕色. It was already redrawn once with that feedback and still did not pass.

**怎么修**

1. 先看一眼下面这张图：如果你觉得没问题，点「这张可以，就用它」，不再花钱重画。
2. 确实画错了就点「重画这一页」（会再产生一次图片费用）。
3. 如果同一个角色反复不一致，检查该角色的设定图是否清楚，或换一个图片模型。

<details><summary>How to fix</summary>

1. Look at the drawing below: if it looks right to you, choose “Use this page” and nothing is redrawn.
2. If it really is wrong, choose “Redraw this page” (another image charge).
3. If the same character keeps failing, check that its character sheet is clear, or try another image model.

</details>

按钮「重画这一页」：重试失败的步骤，已完成的步骤保留。

<a id="model_key_missing"></a>
## 配音模型还没有配置密钥

*The narration model has no API key* · `model_key_missing`

**典型错误信息：** `TTS 模型缺少 API Key，请在 .env 配置 TTS_API_KEY 或 OPENAI_API_KEY。`

调用配音模型需要 API Key，但当前没有读到。

> The narration model needs an API key and none was found.

**怎么修**

1. 在项目根目录的 .env 设置 TTS_API_KEY。改完 .env 不需要重启服务。
2. 回到这里继续。

<details><summary>How to fix</summary>

1. Set TTS_API_KEY in the project's .env. No restart is needed after editing .env.
2. Come back here and continue.

</details>

按钮「从中断处继续」：重试失败的步骤，已完成的步骤保留。

<a id="model_auth"></a>
## 配音模型拒绝了请求

*The narration model refused the request* · `model_auth`

**典型错误信息：** `HTTP 401 from Google TTS: API key not valid. [[tts:auth]]`

配音模型的服务商返回了「无权限」：密钥可能填错、已失效，或没有开通对应接口。

> The narration model's provider said the key is not allowed: it may be wrong, expired, or the API is not enabled.

**怎么修**

1. 检查 .env 里的 TTS_API_KEY 是否正确、对应 API 是否已启用。改完 .env 不需要重启服务。
2. 改好后继续。

<details><summary>How to fix</summary>

1. Check TTS_API_KEY in .env and that the API is enabled. No restart is needed after editing .env.
2. Then continue.

</details>

按钮「从中断处继续」：重试失败的步骤，已完成的步骤保留。

<a id="model_quota"></a>
## 图片模型额度不足

*The image model is out of quota* · `model_quota`

**典型错误信息：** `HTTP 429 from image API: You exceeded your current quota. [[image:quota]]`

服务商说这个账户的余额或额度用完了。

> The provider says this account has run out of balance or quota.

**怎么修**

1. 到服务商后台充值或换一个有额度的密钥。
2. 然后回到这里继续。

<details><summary>How to fix</summary>

1. Top up at the provider, or use a key with quota.
2. Then come back and continue.

</details>

按钮「从中断处继续」：重试失败的步骤，已完成的步骤保留。

<a id="model_rate_limit"></a>
## 多模态模型暂时限流

*The multimodal model is rate-limiting* · `model_rate_limit`

**典型错误信息：** `Multimodal provider returned 429: Too Many Requests [[multimodal:rate_limit]]`

请求太多或额度用完了，服务商暂时拒绝了请求。

> Too many requests, or the quota is used up.

**怎么修**

1. 等几分钟再继续；如果反复出现，检查账户额度。

<details><summary>How to fix</summary>

1. Wait a few minutes and continue; if it keeps happening, check your quota.

</details>

按钮「从中断处继续」：重试失败的步骤，已完成的步骤保留。
这通常是暂时的，稍后重试一般就能恢复。

<a id="model_unavailable_name"></a>
## 文本模型的模型名不可用

*The text model name is not available* · `model_unavailable_name`

**典型错误信息：** `LLM 请求失败：The model `gpt-missing` does not exist. [[text:model]]`

服务商说你的账号（或网关分组）不能使用这个模型名。

> The provider says your account (or gateway group) cannot use this model.

**怎么修**

1. 在 .env 把 LLM_MODEL 改成服务商后台列出的、你有权限使用的模型名。改完 .env 不需要重启服务。
2. 改好后继续。

<details><summary>How to fix</summary>

1. Set LLM_MODEL in .env to a model your provider lists for your account. No restart is needed after editing .env.
2. Then continue.

</details>

按钮「从中断处继续」：重试失败的步骤，已完成的步骤保留。

<a id="model_timeout"></a>
## 文本模型响应超时

*The text model did not answer in time* · `model_timeout`

**典型错误信息：** `LLM 请求失败：timed out [[text:timeout]]`

模型服务在规定时间内没有返回结果，通常是服务繁忙或网络不稳定。

> The model service did not reply in time, usually because it was busy or the network was slow.

**怎么修**

1. 直接重试一般就能成功；反复出现请检查模型服务或网络。

<details><summary>How to fix</summary>

1. Trying again usually works; if it keeps happening, check the service or network.

</details>

按钮「从中断处继续」：重试失败的步骤，已完成的步骤保留。
这通常是暂时的，稍后重试一般就能恢复。

<a id="model_unavailable"></a>
## 配音模型暂时不可用

*The narration model is down for now* · `model_unavailable`

**典型错误信息：** `HTTP 503 from TTS API: Service Unavailable [[tts:server]]`

服务商那边出了问题（5xx 错误），不是你的配置导致的。

> The provider had an error (5xx). It is not caused by your settings.

**怎么修**

1. 稍后继续即可。

<details><summary>How to fix</summary>

1. Continue a little later.

</details>

按钮「从中断处继续」：重试失败的步骤，已完成的步骤保留。
这通常是暂时的，稍后重试一般就能恢复。

<a id="network"></a>
## 连不上图片模型

*Could not reach the image model* · `network`

**典型错误信息：** `Could not reach image API: [Errno 61] Connection refused [[image:network]]`

网络请求没有到达服务商，可能是网络、代理或地址填错。

> The request did not reach the provider: check the network, proxy or address.

**怎么修**

1. 检查网络和 .env 里的服务地址（BASE_URL），然后继续。

<details><summary>How to fix</summary>

1. Check the network and the BASE_URL values in .env, then continue.

</details>

按钮「从中断处继续」：重试失败的步骤，已完成的步骤保留。

<a id="model_output_truncated"></a>
## 模型的回答太长，被截断了

*The model's answer was cut off* · `model_output_truncated`

**典型错误信息：** `模型输出达到长度上限被截断（max_tokens=8000）。 [[text:truncated]]`

故事规划的内容超过了模型这次允许输出的长度，返回的结果不完整，所以没法用。

> The story plan was longer than the model was allowed to write, so the answer came back incomplete.

**怎么修**

1. 在 .env 里调大 LLM_MAX_OUTPUT_TOKENS（默认 16000），重启服务后点继续。
2. 如果调大后模型报 400，说明它不支持这么长的输出，换一个输出更长的模型。

<details><summary>How to fix</summary>

1. Raise LLM_MAX_OUTPUT_TOKENS in .env (default 16000), restart, then continue.
2. If the model then returns 400, it cannot write that much; switch to a model with a longer output.

</details>

按钮「从中断处继续」：重试失败的步骤，已完成的步骤保留。

<a id="story_logic_unclear"></a>
## 故事的关键情节没讲清楚

*The story's key reasoning is not explained* · `story_logic_unclear`

**典型错误信息：** `story.logic_unclear：只听旁白讲不清关键情节（谁怎样发现了作弊）。`

系统只听这一集的旁白，回答不出关键问题（比如作弊是怎么被发现的）。自动改写过一次旁白，仍然不够清楚。

> Listening only to the narration, the checker could not answer the story's key question (for example, how the cheating was found out). The narration was rewritten once and is still unclear.

**怎么修**

1. 重新生成剧本和分镜，通常第二次就能讲清楚。
2. 也可以在分镜里直接修改那几格的旁白，把线索和推理写出来。

<details><summary>How to fix</summary>

1. Regenerate the script and storyboard; it usually becomes clear on the second try.
2. Or edit the narration of those frames yourself so it states the clue and the reasoning.

</details>

按钮「从中断处继续」：重试失败的步骤，已完成的步骤保留。

<a id="multimodal_missing"></a>
## 多模态模型没有配置

*The multimodal model is not set up* · `multimodal_missing`

**典型错误信息：** `角色审核不可用：多模态模型未配置。`

每一页漫画画好后都要用多模态模型核对角色是否一致，目前它不可用。

> Every drawn page is checked against the character sheets by the multimodal model, which is not available.

**怎么修**

1. 在 .env 设置 MULTIMODAL_ENABLED=true、MULTIMODAL_BASE_URL 和 MULTIMODAL_API_KEY。改完 .env 不需要重启服务。

<details><summary>How to fix</summary>

1. Set MULTIMODAL_ENABLED=true, MULTIMODAL_BASE_URL and MULTIMODAL_API_KEY in .env. No restart is needed after editing .env.

</details>

按钮「从中断处继续」：重试失败的步骤，已完成的步骤保留。

<a id="image_canvas_missing"></a>
## 还没有设置图片尺寸

*The image size is not set* · `image_canvas_missing`

**典型错误信息：** `image_canvas_profile_missing`

漫画页需要按图片模型支持的精确 16:9 尺寸出图，目前没有设置。

> Comic pages are drawn at an exact 16:9 size your image model supports, and none is set.

**怎么修**

1. 在 .env 加一行 IMAGE_CANVAS_SIZE=2048x1152（16:9 尺寸）。改完 .env 不需要重启服务。

<details><summary>How to fix</summary>

1. Add IMAGE_CANVAS_SIZE=2048x1152 to .env (a 16:9 size). No restart is needed after editing .env.

</details>

按钮「从中断处继续」：重试失败的步骤，已完成的步骤保留。

<a id="image_size_rejected"></a>
## 图片模型不接受这个尺寸

*The image model does not accept this size* · `image_size_rejected`

**典型错误信息：** `HTTP 400 from image API: Invalid size '2048x1152'. Supported sizes are 1024x1024. [[image:request]]`

GPT Image 2 及以后的模型会自动换成合规的尺寸；这个模型有自己的尺寸规则。服务商返回：HTTP 400 from image API: Invalid size '2048x1152'. Supported sizes are 1024x1024.

> Sizes are adjusted automatically for GPT Image 2 and later; this model has its own rules. The provider said: HTTP 400 from image API: Invalid size '2048x1152'. Supported sizes are 1024x1024.

**怎么修**

1. 把 .env 的 IMAGE_CANVAS_SIZE 改成这个模型支持的 16:9 尺寸，或把 IMAGE_MODEL 换成 gpt-image-2.6-flare / gpt-image-2.6-sunburst。改完 .env 不需要重启服务。
2. 改好后继续。

<details><summary>How to fix</summary>

1. Set IMAGE_CANVAS_SIZE in .env to a 16:9 size this model supports, or change IMAGE_MODEL to gpt-image-2.6-flare or gpt-image-2.6-sunburst. No restart is needed after editing .env.
2. Then continue.

</details>

按钮「从中断处继续」：重试失败的步骤，已完成的步骤保留。

<a id="ffmpeg_missing"></a>
## 本机缺少视频处理工具

*The video tool is missing* · `ffmpeg_missing`

**典型错误信息：** `ffmpeg not found on PATH`

合成视频需要 ffmpeg，但没有找到。

> Rendering video needs ffmpeg, which was not found.

**怎么修**

1. 安装 ffmpeg（macOS：brew install ffmpeg），然后继续。

<details><summary>How to fix</summary>

1. Install ffmpeg (macOS: brew install ffmpeg), then continue.

</details>

按钮「从中断处继续」：重试失败的步骤，已完成的步骤保留。

<a id="quality_gate"></a>
## 质量检查没有通过

*A quality check did not pass* · `quality_gate`

**典型错误信息：** `质检未通过：第 3 集字幕与配音时长不一致。`

系统检查发现问题：质检未通过：第 3 集字幕与配音时长不一致。

> The check reported: 质检未通过：第 3 集字幕与配音时长不一致。

**怎么修**

1. 继续时会重新生成没通过的部分；反复失败时可以调整创作设定。

<details><summary>How to fix</summary>

1. Continuing regenerates what failed; if it keeps failing, adjust the setup.

</details>

按钮「从中断处继续」：重试失败的步骤，已完成的步骤保留。

<a id="known_bug_fixed"></a>
## 同一个步骤被执行了两次

*A step was run twice* · `known_bug_fixed`

**典型错误信息：** `cannot transition node from succeeded to running`

你在其他页面还在生成时点了继续（或审核裁决），旧版本因此同时开了两条执行线，同一步骤被执行了两次，任务就停了。这是程序问题，不是你的配置有误，新版本已修复。已完成的步骤都保留着。

> Continuing while other pages were still being drawn started a second run of the same job, so a step ran twice and the job stopped. This was a TaleToon bug, not your settings, and it is fixed. Finished steps are kept.

**怎么修**

1. 在项目目录运行 git pull，然后重启 ./run-web.sh。
2. 回到这一页点继续，中断的步骤会重新排队，已完成的不会重做。

<details><summary>How to fix</summary>

1. Run git pull in the project folder, then restart ./run-web.sh.
2. Come back here and continue; interrupted steps are queued again and finished ones are not redone.

</details>

按钮「从中断处继续」：重试失败的步骤，已完成的步骤保留。

<a id="unknown"></a>
## 这一步没能完成

*This step did not finish* · `unknown`

**典型错误信息：** `something unexpected happened`

系统返回：something unexpected happened

> The system said: something unexpected happened

**怎么修**

1. 先试一次继续；如果同样的错误再次出现，把技术详情发给维护者。

<details><summary>How to fix</summary>

1. Try once more; if the same error comes back, send the technical details to the maintainer.

</details>

按钮「从中断处继续」：重试失败的步骤，已完成的步骤保留。
