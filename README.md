# weiguo-agent（本地 Ollama + DeepSeek 双后端的最小 Agent）

一个不依赖任何框架的最小 AI Agent：约 600 行 Python，能读写文件、创建目录、列目录、执行 shell 命令。
模型既可以跑在本地（Ollama），也可以走 DeepSeek 云端 API（用 API key）。

```
weiguo-agent/
├── weiguo.py          # 主程序：agent 循环、双后端客户端、流式输出、上下文裁剪
├── tools.py           # 6 个工具 + 路径沙箱
├── config.json        # 配置（默认模型、上下文长度、DeepSeek 设置等）
├── .env               # 可选：存放 DEEPSEEK_API_KEY（自己创建）
├── assets/            # Logo：logo.png / logo-light.png / logo.svg / logo-light.svg
│   └── make_logo.py   # 重新生成 logo：python3 assets/make_logo.py
└── README.md
```

![weiguo-agent logo](assets/logo.png)

## 快速开始（克隆仓库后）

```bash
git clone https://github.com/<你的用户名>/weiguo-agent.git
cd weiguo-agent
cp config.example.json config.json     # 个人配置（config.json 已加入 .gitignore，不会进 git）
chmod +x weiguo.py
./weiguo.py                            # 或 python3 weiguo.py
```

> 需要本机已安装 Ollama 并拉取模型（`ollama pull qwen3:1.7b`）；用 DeepSeek 则在 `.env` 里填 `DEEPSEEK_API_KEY`。

## 1. 启动本地模型（Ollama）

Ollama 已安装并注册为 systemd 服务（`systemctl status ollama`），默认只监听 `127.0.0.1:11434`。

已下载的模型：

| 模型 | 大小 | 这台 X220 上的实测速度 | 说明 |
|---|---|---|---|
| `qwen3:1.7b` | 1.4 GB | 生成 ~4 tok/s，prefill ~10 tok/s | **默认**，日常够用 |
| `qwen3:4b` | 2.5 GB | 生成 ~1.2 tok/s | 质量更好但太慢，不推荐在这台机器用 |

```bash
ollama pull qwen3:1.7b      # 如果被删了可以重新拉
ollama list                 # 查看已下载模型
```

> 纯 CPU 老机器（i3-2350M / 无 GPU）跑本地模型会比较慢，复杂任务建议切到 DeepSeek。

## 2. 配置 DeepSeek API Key（可选）

模型名以 `deepseek` 开头时自动走 DeepSeek API。Key 的提供方式（按优先级）：

1. 环境变量：`export DEEPSEEK_API_KEY=sk-xxxx`
2. `~/weiguo-agent/.env` 文件里写一行：`DEEPSEEK_API_KEY=sk-xxxx`
3. 启动参数：`weiguo --model deepseek-chat --key sk-xxxx`
4. 交互模式里输入：`/key sk-xxxx`（会保存到 `config.json`，文件权限自动设为 600）
5. 直接写进 `config.json` 的 `deepseek_api_key` 字段

其他可配置项（`config.json`）：
- `deepseek_base_url`：默认 `https://api.deepseek.com`，也可用环境变量 `DEEPSEEK_BASE_URL` 覆盖（方便接代理或兼容端点）
- `deepseek_model`：默认 `deepseek-chat`

可用模型：`deepseek-chat`（快、便宜）、`deepseek-reasoner`（带推理过程，思考内容会以灰色显示）。

## 3. 运行

```bash
weiguo                                          # 交互模式（默认本地 qwen3:1.7b）
weiguo "统计当前目录有多少个 py 文件"            # 单次任务（本地模型）
weiguo --model deepseek-chat "帮我重构 utils.py" # 单次任务（DeepSeek）
weiguo --workdir ~/myproject                    # 指定工作目录
weiguo --model qwen3:4b                         # 临时换本地模型
weiguo --yes "..."                              # 自动允许所有 shell 命令（危险）
weiguo --no-approve "..."                       # 拒绝所有 shell 命令
```

交互模式里的命令：

| 命令 | 作用 |
|---|---|
| `/help` | 显示帮助 |
| `/reset` | 清空对话历史 |
| `/think` | 切换思考模式（开启后灰色显示推理过程）；也可在输入里写 `/no_think` 临时关闭 |
| `/model deepseek-chat` | 切换到 DeepSeek（或 `/model qwen3:1.7b` 切回本地） |
| `/key sk-xxxx` | 设置并保存 DeepSeek API Key |
| `/exit` | 退出 |

## 3.5 界面效果

- 启动时显示暖橙色 `weiguo` 字标横幅（见上方 logo）。
- 模型思考/首轮 prefill 等待期间，显示 Claude Code 风格动态指示：橙色旋转星芒 + 轮换动词（思考中 / 分析中 / 推敲中…）+ 已用秒数，可随时 Ctrl+C 中断。
- 工具调用以 `🔧 工具名(参数)` 显示，思考内容灰色显示。

## 4. 安全设计

- **路径沙箱**：所有文件工具只能访问 `--workdir` 目录内的路径，`../` 越界会被拒绝。
- **命令确认**：`run_shell` 默认逐条询问，`y` 允许、`n` 拒绝、`a` 本次会话全部允许。
- **步数上限**：`max_steps`（默认 20）防止模型死循环。
- **上下文裁剪**：历史超过 `max_history_chars` 时丢弃最旧的消息。

## 5. 工作原理

```
用户输入
   ↓
[system 提示词 + 历史 + 工具 schema]
   ├─ 模型名不以 deepseek 开头 → 本地 Ollama  POST /api/chat（NDJSON 流）
   └─ 模型名以 deepseek 开头   → DeepSeek API POST /chat/completions（SSE 流）
   ↓
模型返回 tool_calls？ ── 否 ──→ 打印回答，结束
   ↓ 是
执行工具 → 把结果作为 role=tool 消息追加到历史 → 回到模型
```

两种后端的工具调用格式在内部已统一，对话中途切换模型/后端也能继续。

## 6. 扩展

- **加工具**：在 `tools.py` 里写一个方法，往 `SCHEMAS` 加一条 JSON Schema，再在 `dispatch` 里注册。
- **改人设/规则**：改 `weiguo.py` 里的 `SYSTEM_PROMPT`。
- **换其他云端后端**：任何 OpenAI 兼容接口都可以通过 `DEEPSEEK_BASE_URL` + 以 `deepseek` 开头的模型名接入；如需独立名字可仿照 `DeepSeek` 类新增一个客户端。
