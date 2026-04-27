# OpenClaw 原生上下文 vs lossless-claw 上下文直观对比方案

## 1. 目标

目标是直观对比同一组请求在两种场景下的上下文差异：

- `OpenClaw 原生`
- `接入 lossless-claw`

方案强调两点：

- 原始数据按统一目录结构整理，便于配对
- 报告只展示“摘要 + 差异片段”，避免复杂全量 diff

最终产物包括：

- 规范化的原始数据目录
- 每个 session 一份 Markdown 对比报告

## 2. 原始数据目录结构

原始数据按“来源 -> session -> turn”组织：

```text
context-compare/
  openclaw-native/
    session-001/
      turn-001-request.json
      turn-001-response.txt
      turn-002-request.json
      turn-002-response.txt
  lossless-claw/
    session-001/
      turn-001-request.json
      turn-001-response.txt
      turn-002-request.json
      turn-002-response.txt
  reports/
    session-001.md
```

规则：

- 顶层目录固定为：
  - `openclaw-native`
  - `lossless-claw`
- 两边 `session-001` 必须表示同一组实验
- 两边 `turn-001` 必须表示同一轮问题
- 如果真实 session id 不稳定，优先用实验编号而不是系统 session id

## 3. 报告结构

每个 session 生成一份 Markdown 报告，每轮一个小节。

每轮只展示 4 块内容：

1. 摘要
2. `System` 差异
3. `Messages` 差异
4. 参数差异与结论

模板如下：

```md
# Session 001

## Turn 001

### 摘要
- model: xxx
- messages 数量: 8 -> 11
- system 长度: 1200 -> 1850
- tools 数量: 5 -> 5
- tool_choice: none -> auto

### System 差异
- 原生特有片段：
  - `...`
- lossless-claw 新增片段：
  - `...`

### Messages 差异
- 新增 message 片段：
  - role=system: `...`
- 改写 message 片段：
  - 原生: `...`
  - lossless-claw: `...`

### 参数差异
- stream: true -> true
- tool_choice: none -> auto
- 其他参数无明显变化

### 结论
- lossless-claw 本轮新增了什么
- 这些变化可能如何影响模型行为
```

## 4. 对比规则

每个 `request.json` 只提取固定字段：

- `body.model`
- `body.messages.length`
- `body.tools.length`
- `body.tool_choice`
- `body.stream`
- `body.max_completion_tokens` / `body.max_tokens`

### 4.1 System 差异

提取第一条 `role=system` 的完整文本，做差异分析，但报告里只展示差异片段。

展示规则：

- 只列变化片段，不贴全文
- 每个片段最多 `120-200` 字符
- 每轮最多展示 `3-5` 个 system 差异片段
- 共同部分省略

推荐展示方式：

- `原生特有片段`
- `lossless-claw 新增片段`
- 必要时可用简化 diff 风格

### 4.2 Messages 差异

对 `messages` 中每条消息提取：

- `index`
- `role`
- 文本长度
- 前 `50-80` 字摘要

比较时只报告：

- 新增 message
- 删除 message
- 明显改写 message

展示规则：

- 只展示有变化的 message
- 每条只展示摘要或变化片段
- 每轮最多展示 `5-8` 条 message 差异片段
- 不贴完整 `messages` 数组

推荐展示方式：

- 新增片段：`role=...: ...`
- 改写片段：`原生: ...` / `lossless-claw: ...`

### 4.3 参数差异

只展示关键参数变化：

- `model`
- `tools` 数量
- `tool_choice`
- `stream`
- token 相关参数

如果无明显变化，直接写：

- `其他参数无明显变化`

## 5. 实验规则

为了保证对比公平，每组样本必须满足：

- 同一个问题
- 同一个模型
- 同样的工具开关
- 同样的 `stream` 配置
- 同样的会话阶段
- 原生与 `lossless-claw` 各跑一遍

建议固定问题集，至少覆盖：

1. 普通问答
   - `介绍一下西安`
2. 上下文延续
   - `把你刚才说的整理成 3 点`
3. 工具/外部信息
   - `查下明天西安天气`
   - `查下西安到深圳航班`

## 6. 验收标准

方案完成后，报告应满足：

- 能一眼看出 system 是否被增强或注入额外规则
- 能看出 messages 是否新增、删除或改写
- 能看到关键差异片段，而不需要回去翻完整 JSON
- 能快速判断 lossless-claw 相比原生到底改变了什么
- 不会因为展示过多全文而失去可读性

## 7. 说明

- 当前重点是“直观对比”，不是做完整语义审计
- `response.txt` 仅作为辅助参考，不作为主对比对象
- 报告默认优先展示差异片段，而不是完整原文
- 若某轮差异过多，只展示最关键的前几条差异片段
