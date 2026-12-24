# 聚合网关（Aggregate Gateway）

把多个 AI 编程产品账号与本地 / 云端模型服务，统一接成一套运行在本机的 OpenAI / Anthropic 兼容模型 API。

- **本地运行、无云端中转**：仅监听 `127.0.0.1`（默认端口 `18792`，占用时自动顺延），数据与密钥保存在本机。
- **多协议兼容**：对外提供 OpenAI Chat Completions、Codex Responses 与 Anthropic Messages 接口。
- **统一路由与模型组**：模型别名映射、链路优先级 / 负载分配、代理配置与连通测试。
- **多来源接入**：
  - Windows 客户端自动识别：WorkBuddy、Trae、Qoder 等（读取本机已登录凭证，支持 DPAPI 解密）；
  - 手动 API Key / 自定义接口：OpenAI / Codex、Anthropic / Claude Code、Gemini、Qwen、Kimi、智谱 GLM、DeepSeek 等；
  - 本地模型服务：Ollama、LM Studio 等 OpenAI 兼容端点。
- **Web 控制台 / 桌面窗口**：原生桌面窗口（Windows WebView2，macOS WKWebView）或浏览器控制台。

详细使用说明见 [`使用说明.md`](./使用说明.md)。

## 快速开始（源码运行）

```bash
python -m pip install -r requirements.txt
python app.py
```

常用参数：

```bash
python app.py --desktop          # 使用原生桌面窗口
python app.py --browser          # 强制使用浏览器打开控制台
python app.py --port 18800       # 指定起始端口
python app.py --demo             # 演示模式（临时目录，不读取真实账号）
python app.py --no-auto-connect  # 启动时不自动扫描本机产品与 API Key
```

## 打包

### Windows（生成单文件 exe）

```bash
pip install pyinstaller pywebview
pyinstaller Agent-Bridge.spec
python make_release.py   # 生成源码包、第三方许可、outputs/聚合网关.exe 及 sha256
```

产物位于 `outputs/聚合网关.exe`（Windows 10/11，桌面窗口依赖 Edge WebView2 Runtime）。

### macOS（生成 `聚合网关.app`）

PyInstaller 不支持跨系统编译，macOS 包必须在 macOS 环境中构建。提供两种方式：

1. **GitHub Actions 云端构建（无需本地 Mac）**
   - 在仓库 **Actions -> Build macOS App -> Run workflow** 手动触发（可选 `both` / `arm64` / `x86_64`）；
   - 或推送 `v*` 标签（如 `git push origin v0.3.0`），构建完成后 zip 会自动附加到对应的 **GitHub Release**。
   - 下载后在终端执行（未做 Apple 开发者公证，去掉隔离属性后即可正常双击打开）：
     ```bash
     xattr -cr /path/to/聚合网关.app
     ```
2. **本地 Mac 构建**
   ```bash
   python3 -m pip install -r requirements.txt
   python3 build_mac.py
   ```
   产物位于 `dist/聚合网关.app` 和 `dist/聚合网关-macOS-<架构>.zip`。

> **macOS 功能说明**：macOS 下可使用手动添加 API Key、自定义 OpenAI 兼容接口与统一路由网关；Windows 专属的本机客户端自动扫描（`%LOCALAPPDATA%` 路径、注册表与 DPAPI 解密）不会生效。

## 运行测试

```bash
python -m unittest discover -s tests -p "test_*.py"
```

## License

MIT License（见 [`LICENSE`](./LICENSE)；WorkBuddy resolver 相关代码另见 `LICENSE-WorkBuddy-Shared-Model.txt`）。
