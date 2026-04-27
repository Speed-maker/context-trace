# 上下文对比工具操作指导

本文档说明如何基于仓库中的抓包结果，对比：

- `OpenClaw 原生上下文`
- `接入 lossless-claw 后的上下文`

该实现不会改动现有 `proxy.py` 代理逻辑，分析流程全部通过独立脚本完成。

## 1. 目录说明

现有抓包原始数据仍保存在：

```text
payload_logs/
```

对比实验目录会新建在：

```text
context-compare/
```

结构如下：

```text
context-compare/
  openclaw-native/
  lossless-claw/
  reports/
```

## 2. 初始化对比目录

在仓库根目录执行：

```powershell
python compare_contexts.py init
```

## 3. 归档单轮实验数据

### 3.1 归档原生上下文

```powershell
python compare_contexts.py organize `
  --source native `
  --session session-001 `
  --turn 1 `
  --request payload_logs\20260425_103926_e4458c7c_request.json `
  --response payload_logs\20260425_103926_e4458c7c_response.txt
```

### 3.2 归档 lossless-claw 上下文

```powershell
python compare_contexts.py organize `
  --source lossless `
  --session session-001 `
  --turn 1 `
  --request payload_logs\20260425_104039_89e68273_request.json `
  --response payload_logs\20260425_104039_89e68273_response.txt
```

说明：

- `--session` 用实验编号配对，例如 `session-001`
- `--turn` 表示同一 session 下的第几轮
- 原生和 lossless-claw 的同一轮必须使用相同的 `session` 和 `turn`
- 脚本会复制文件，不会移动或删除原始 `payload_logs`

## 4. 批量导入一整批实验

如果你已经把一组实验抓包整理到单独目录，推荐直接用批量导入。

例如：

```text
payload_batches/
  native-session-001/
    20260425_103926_xxx_request.json
    20260425_103926_xxx_response.txt
    20260425_104039_xxx_request.json
    20260425_104039_xxx_response.txt
  lossless-session-001/
    20260425_113926_xxx_request.json
    20260425_113926_xxx_response.txt
    20260425_114039_xxx_request.json
    20260425_114039_xxx_response.txt
```

先预览导入结果：

```powershell
python compare_contexts.py collect-batch `
  --source native `
  --session session-001 `
  --from payload_batches\native-session-001 `
  --dry-run
```

确认无误后执行真正导入：

```powershell
python compare_contexts.py collect-batch `
  --source native `
  --session session-001 `
  --from payload_batches\native-session-001

python compare_contexts.py collect-batch `
  --source lossless `
  --session session-001 `
  --from payload_batches\lossless-session-001
```

说明：

- 脚本会自动扫描 `*_request.json`
- 通过同名前缀自动匹配 `*_response.txt`
- 按文件名顺序自动编号为 `turn-001`、`turn-002`、`turn-003`
- 若目标 turn 已存在，默认拒绝覆盖
- 如需覆盖，追加 `--overwrite`

## 5. 生成对比报告

当同一个 session 的原生与 lossless-claw 数据都归档后，执行：

```powershell
python compare_contexts.py report --session session-001
```

生成结果位于：

```text
context-compare\reports\session-001.md
```

## 6. 报告内容说明

每轮报告包含：

1. 摘要
   - model
   - messages 数量
   - system 长度
   - tools 数量
   - tool_choice

2. `System` 差异
   - 原生特有片段
   - lossless-claw 新增片段

3. `Messages` 差异
   - 新增 message 片段
   - 删除 message 片段
   - 改写 message 片段

4. 参数差异与结论

## 7. 推荐实验方式

为了保证对比有效，建议每组实验满足：

- 同一个问题
- 同一个模型
- 同样的工具开关
- 同样的 `stream` 配置
- 同样的会话阶段

推荐问题集：

1. 普通问答
   - `介绍一下西安`

2. 上下文延续
   - `把你刚才说的整理成 3 点`

3. 工具/外部信息
   - `查下明天西安天气`
   - `查下西安到深圳航班`

## 8. 建议工作流

建议按下面顺序执行：

1. 保持 `context-proxy` 继续抓包
2. 分别完成原生与 lossless-claw 的同题实验
3. 从 `payload_logs` 里挑出对应的请求/响应文件，或先整理成批次目录
4. 单轮可用 `organize`，多轮推荐用 `collect-batch` 归档到 `context-compare`
5. 使用 `report` 生成 Markdown 报告
6. 阅读 `reports\session-xxx.md` 做直观对比

## 9. 注意事项

- 主要对比对象是 `request.json`
- `response.txt` 只作为辅助参考
- 当前报告强调“直观可读”，不是做完整语义审计
- 如果某轮差异过多，报告只会展示最关键的差异片段
