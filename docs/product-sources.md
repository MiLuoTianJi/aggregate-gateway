# 产品接入与官方来源

更新：2026-12-18。公开接口适配使用服务商的 API Key，不等于复用同品牌客户端订阅。客户端目录只识别安装位置、PATH 中的 CLI 或扩展目录；不会生成可调用模型。云端 Agent 不参与本机安装扫描。所有实际模型、价格、可用额度和账号权限以服务商返回结果为准。

## 公开 OpenAI 兼容服务

| 产品 | Provider ID | 官方文档 | 默认 Base URL |
| --- | --- | --- | --- |
| 豆包 / 火山方舟 | `doubao` | https://www.volcengine.com/docs/82379/1330626 | `https://ark.cn-beijing.volces.com/api/v3` |
| MiniMax | `minimax` | https://platform.minimaxi.com/docs/api-reference/text-openai-api | `https://api.minimaxi.com/v1` |
| 硅基流动 | `siliconflow` | https://docs.siliconflow.cn/cn/api-reference/chat-completions/chat-completions | `https://api.siliconflow.cn/v1` |
| OpenRouter | `openrouter` | https://openrouter.ai/docs/quickstart | `https://openrouter.ai/api/v1` |
| Groq | `groq` | https://console.groq.com/docs/openai | `https://api.groq.com/openai/v1` |
| Mistral | `mistral` | https://docs.mistral.ai/api/ | `https://api.mistral.ai/v1` |
| Together AI | `together` | https://docs.together.ai/docs/openai-api-compatibility | `https://api.together.xyz/v1` |
| Grok / xAI | `xai` | https://docs.x.ai/docs/api-reference | `https://api.x.ai/v1` |
| Perplexity / Sonar | `perplexity` | https://docs.perplexity.ai/api-reference/chat-completions-post | `https://api.perplexity.ai` |
| NVIDIA NIM | `nvidia` | https://docs.api.nvidia.com/nim/reference/llm-apis | `https://integrate.api.nvidia.com/v1` |
| 腾讯混元 | `hunyuan` | https://cloud.tencent.com/document/product/1729/111007 | `https://api.hunyuan.cloud.tencent.com/v1` |
| 百度千帆 | `qianfan` | https://cloud.baidu.com/doc/qianfan-api/s/3m7of64lb | `https://qianfan.baidubce.com/v2` |
| 讯飞星火 | `spark` | https://www.xfyun.cn/doc/spark/Web.html | `https://spark-api-open.xf-yun.com/v1` |
| 魔搭 ModelScope | `modelscope` | https://modelscope.cn/docs/model-service/API-Inference/intro | `https://api-inference.modelscope.cn/v1` |
| Fireworks AI | `fireworks` | https://docs.fireworks.ai/tools-sdks/openai-compatibility | `https://api.fireworks.ai/inference/v1` |
| Cerebras | `cerebras` | https://inference-docs.cerebras.ai/resources/openai | `https://api.cerebras.ai/v1` |
| SambaNova | `sambanova` | https://docs.sambanova.ai/cloud/docs/get-started/overview | `https://api.sambanova.ai/v1` |
| Qwen / 百炼国际版 | `dashscope-intl` | https://www.alibabacloud.com/help/en/model-studio/compatibility-of-openai-with-dashscope | `https://dashscope-intl.aliyuncs.com/compatible-mode/v1` |

尚未持有这些平台的全部付费账号，因此没有声称完成各家的真实收费调用实测；适配器的地址、鉴权、模型解析和流式转发在本地模拟端点验证。模型列表端点不存在时，应填写官方提供的模型 ID；不会猜测用户的模型权限。

OpenRouter 模型返回的 `pricing.prompt` 和 `pricing.completion` 均明确为零时，才显示免费标签；不根据产品名或套餐名称推断免费。

## 仅本机发现的产品目录

| 产品 | 官方网站 | 发现方法 |
| --- | --- | --- |
| 豆包桌面版 | https://www.doubao.com/ | 常见目录、Windows 卸载注册表 |
| 千问 | https://www.qianwen.com/ | 常见目录、Windows 卸载注册表 |
| Cursor | https://cursor.com/ | 常见目录、Windows 卸载注册表 |
| Windsurf | https://windsurf.com/ | 常见目录、Windows 卸载注册表 |
| GitHub Copilot | https://github.com/features/copilot | VS Code / Cursor / Windsurf 扩展目录 |
| Google Antigravity | https://antigravity.google/ | 常见目录、Windows 卸载注册表 |
| Augment Code | https://www.augmentcode.com/ | 编辑器扩展目录 |
| Tabnine | https://www.tabnine.com/ | 常见目录、编辑器扩展目录 |
| Zed | https://zed.dev/ | 常见目录、Windows 卸载注册表 |
| Manus | https://manus.im/ | 常见目录、Windows 卸载注册表 |
| 腾讯 CodeBuddy | https://www.codebuddy.cn/ | 常见目录、Windows 卸载注册表 |
| iFlow / 心流 | https://iflow.cn/ | 常见目录、Windows 卸载注册表 |
| 扣子 / Coze | https://www.coze.cn/ | 常见目录、Windows 卸载注册表 |
| Cline | https://cline.bot/ | 编辑器扩展目录 |
| Roo Code | https://roocode.com/ | 编辑器扩展目录 |
| Continue | https://www.continue.dev/ | 编辑器扩展目录 |
| Amazon Q Developer | https://aws.amazon.com/q/developer/ | 编辑器扩展目录 |

图标来源、抓取日期和 SHA256 存在 `bridge/web/logos/sources.json`。使用从官方站点 HTML 声明的 favicon / apple-touch-icon 获取的真实品牌图标，下载后离线打包；获取失败的品牌输出空 `logoUrl`，前端应回退文字。

## 本次新增的 Agent 目录

下列条目均明确标记为产品目录，尚未适配模型转发。桌面端安装位置采用常见路径及 Windows 注册表；CLI 只检测 PATH，不启动命令或读取订阅凭据。

| 产品 | 官方来源 | 识别方式 |
| --- | --- | --- |
| 豆包工作 | https://www.doubao.com/work 、https://www.bytedance.com/newsroom/introducing-doubao-work?locale=zh | 桌面程序路径 |
| 千问 Work / QwenWork | https://help.aliyun.com/zh/qwenwork/desktop-usage 、https://qwenwork.cn/download | 桌面程序路径 |
| 千问 Go! | 阿里巴巴 2026-11-19 财报第 6 页：https://data.alibabagroup.com/ir_filings/HKEX/09988/en/202611192026111900873/2026111900873.pdf | 千问 App 内云端 Agent，不扫描 Windows 安装 |
| Codex CLI | https://developers.openai.com/codex/cli/ | PATH: codex |
| Claude Code | https://code.claude.com/docs/ | PATH: claude |
| Gemini CLI | https://geminicli.com/ | PATH: gemini |
| Qwen Code | https://qwenlm.github.io/qwen-code-docs/ | PATH: qwen |
| CodeBuddy CLI | https://www.codebuddy.cn/docs/cli | PATH: codebuddy |
| Kimi Code | https://www.kimi.com/code | PATH: kimi |
| Aider | https://aider.chat/ | PATH: aider |
| Kiro | https://kiro.dev/ | 桌面程序路径 |
| 文心快码 / Comate | https://comate.baidu.com/ | 桌面程序、编辑器扩展 |
| Replit Agent | https://replit.com/ai | 云端产品目录 |
| MiniMax Agent | https://agent.minimaxi.com/ | 云端产品目录 |

当前共 64 项内置产品：33 项已有模型服务适配器，31 项为 Agent 产品目录。适配器仍需有效凭据和上游验证才能显示为已连接；并非 64 项均可直接复用订阅。
