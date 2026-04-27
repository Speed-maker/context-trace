# Context Proxy 设计与验证说明

## 1. 目标

这个项目用于在 OpenClaw 和真实大模型 API 之间放置一个本地透明代理，完成两件事：

1. 抓取并保存 OpenClaw 发出的完整请求上下文。
2. 抓取并保存模型返回的原始响应内容，包括普通 JSON 和流式 SSE。

当前默认目标是 DeepSeek OpenAI 兼容接口。

## 2. 当前配置

当前配置文件 [config.json](/C:/Users/Lenovo/context-proxy/config.json)：

```json
{
  "LISTEN_PORT": 8080,
  "TARGET_BASE_URL": "https://api.deepseek.com/",
  "LOG_DIR": "./payload_logs"
}
```

含义：

- 本地监听地址：`http://127.0.0.1:8080`
- 实际上游：`https://api.deepseek.com/`
- 抓包输出目录：`./payload_logs`

## 3. 当前实现要点

代理实现位于 [proxy.py](/C:/Users/Lenovo/context-proxy/proxy.py)，当前版本已经处理了这些关键问题：

- 转发请求时 `trust_env=False`，避免 Python 继承系统代理导致本地链路被污染。
- 正确拼接上游 `baseUrl` 和请求路径，避免 `/v1/v1/...` 重复。
- 透传上游 `status_code` 和响应头，不再把错误伪装成 `200 OK`。
- 请求日志中的 `Authorization` 自动脱敏。
- 支持普通 JSON 和 `text/event-stream` 流式返回。

## 4. 抓包文件说明

每次请求会生成一组文件：

- `*_request.json`
- `*_response.txt`

说明：

- `request.json` 保存方法、路径、请求头、请求体。
- `response.txt` 保存上游原始响应。
- 如果是流式请求，`response.txt` 中保存的是完整 SSE 原文。

## 5. 已验证通过的链路

截至 2026-04-24，下面这些链路已经实测通过：

1. 本地 mock 上游测试通过。
2. 真实 DeepSeek 非流式请求通过。
3. 真实 DeepSeek 流式 SSE 请求通过。
4. OpenClaw CLI 通过 gateway 调用 DeepSeek，并成功经过本代理。

已确认有效的最小验证结果：

- OpenClaw 命令：

```powershell
node .\openclaw.mjs infer model run --gateway --model deepseek/deepseek-reasoner --prompt "Reply with exactly pong" --json
```

- 返回结果：

```json
{
  "ok": true,
  "capability": "model.run",
  "transport": "gateway",
  "provider": "deepseek",
  "model": "deepseek-reasoner",
  "attempts": [],
  "outputs": [
    {
      "text": "pong",
      "mediaUrl": null
    }
  ]
}
```

- `context-proxy` 日志中可见：

```text
[Req] ... -> POST /v1/chat/completions
... 200 OK
```

这说明 OpenClaw -> gateway -> context-proxy -> DeepSeek 这条链路已经打通。

## 6. 关键注意事项

### 6.1 OpenClaw 启动时必须规避系统代理污染

这台机器存在系统代理环境变量：

- `http_proxy=http://127.0.0.1:10809`
- `https_proxy=http://127.0.0.1:10809`

如果不给 OpenClaw 增加 `NO_PROXY`，它会把访问本地代理 `127.0.0.1:8080` 的请求也错误走系统代理，表现为：

- OpenClaw 内部超时
- `context-proxy` 窗口没有任何 `[Req]`

因此启动 OpenClaw gateway 时，必须显式设置：

```powershell
$env:NO_PROXY="127.0.0.1,localhost,::1"
$env:no_proxy="127.0.0.1,localhost,::1"
```

### 6.2 OpenClaw 当前建议跳过 channels 启动

为避免 gateway 启动阶段被 sidecars / channels 拖慢，当前建议在验证模型链路时增加：

```powershell
$env:OPENCLAW_SKIP_CHANNELS="1"
```

## 7. OpenClaw 侧推荐配置

OpenClaw 主配置位于：

- [C:\Users\Lenovo\.openclaw\openclaw.json](/C:/Users/Lenovo/.openclaw/openclaw.json)

OpenClaw agent provider 配置位于：

- [C:\Users\Lenovo\.openclaw\agents\main\agent\models.json](/C:/Users/Lenovo/.openclaw/agents/main/agent/models.json)

当前验证使用的是自定义 provider：

- provider: `deepseek`
- model: `deepseek-reasoner`
- baseUrl: `http://127.0.0.1:8080/v1`

## 8. 验证操作步骤

下面这套步骤是当前环境下已经验证通过的标准操作。

### 8.1 启动 context-proxy

在第一个 PowerShell 窗口执行：

```powershell
cd C:\Users\Lenovo\context-proxy
python -m pip install -r requirements.txt
python proxy.py
```

预期：

- 监听 `http://127.0.0.1:8080`
- 保持窗口不要关闭

### 8.2 启动 OpenClaw gateway

在第二个 PowerShell 窗口执行：

```powershell
cd D:\github\openclaw
$env:OPENCLAW_SKIP_CHANNELS="1"
$env:NO_PROXY="127.0.0.1,localhost,::1"
$env:no_proxy="127.0.0.1,localhost,::1"
node .\openclaw.mjs gateway run --force --port 18789 --verbose
```

预期：

- 日志中出现 `[gateway] ready`

如果没有 `ready`，不要继续测模型链路。

### 8.3 通过 CLI 做最小链路验证

在第三个 PowerShell 窗口执行：

```powershell
cd D:\github\openclaw
node .\openclaw.mjs infer model run --gateway --model deepseek/deepseek-reasoner --prompt "Reply with exactly pong" --json
```

预期：

- 命令返回 `ok: true`
- 输出文本为 `pong`
- `context-proxy` 窗口出现：

```text
[Req] ... -> POST /v1/chat/completions
```

### 8.4 验证抓包文件是否落盘

查看目录 [payload_logs](/C:/Users/Lenovo/context-proxy/payload_logs)。

预期能看到类似文件：

- `20260424_xxxx_request.json`
- `20260424_xxxx_response.txt`

其中：

- `request.json` 可用于分析发送给模型的上下文
- `response.txt` 可用于分析模型原始返回

## 9. 用于 OpenClaw 上下文差异对比的方法

要比较同一会话前后两轮上下文差异，按这个顺序操作：

1. 发第一轮请求。
2. 记录对应的 `*_request.json`。
3. 在同一会话发第二轮请求。
4. 再记录第二份 `*_request.json`。
5. 对比两份文件中的 `body.messages`。

重点看：

- 是否新增用户消息
- 是否新增 assistant 历史回复
- system prompt 是否变化
- 工具注入或插件注入上下文是否变化
- `model`、`stream`、其他参数是否变化

建议始终按时间顺序连续比较：

1. 请求 1 vs 请求 2
2. 请求 2 vs 请求 3
3. 请求 3 vs 请求 4

不要跳着比。

## 10. 常见故障判断

### 10.1 `context-proxy` 没有任何 `[Req]`

通常优先检查：

1. `proxy.py` 是否还在运行
2. gateway 是否已经出现 `[gateway] ready`
3. OpenClaw 启动窗口是否设置了 `NO_PROXY`
4. OpenClaw 实际调用的模型是否是 `deepseek/deepseek-reasoner`

### 10.2 `GET /models` 返回 401

这是正常现象之一。  
OpenClaw 有时会先做模型探测，请求 `/models` 未带有效鉴权时会返回 `401`，不影响后续真正的 `/v1/chat/completions` 调用。

### 10.3 `infer model run` 超时

优先检查是否忘了设置：

```powershell
$env:NO_PROXY="127.0.0.1,localhost,::1"
$env:no_proxy="127.0.0.1,localhost,::1"
```

这是当前环境下最容易导致链路假死的问题。
