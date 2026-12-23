# weiguo-agent

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
![Python](https://img.shields.io/badge/Python-3.8%2B-blue.svg)
![Ollama](https://img.shields.io/badge/Local-Ollama-orange.svg)
![DeepSeek](https://img.shields.io/badge/Cloud-DeepSeek-4D6BFE.svg)

一个从零手写、不依赖任何 Agent 框架的最小本地 AI Agent：约 600 行 Python，支持本地 Ollama 模型和 DeepSeek 云端 API，能读写文件、创建目录、执行 shell 命令。

![weiguo-agent logo](assets/logo.png)

## ✨ 特性

- **双后端**：本地 Ollama（`/api/chat` NDJSON 流）或 DeepSeek API（OpenAI 兼容 SSE 流）；模型名以 `deepseek` 开头自动走云端，内部工具调用格式已统一，对话中途切换模型也能继续
- **8 个工具**：`list_dir` / `make_dir` / `read_file` / `write_file` / `edit_file` / `run_shell` / `system_info` / `open_url`
- **Linux 发行版自动探测**：启动时读取 `/etc/os-release` 并检测 `apt` / `dnf` / `pacman` / `zypper` / `apk` / `flatpak` / `snap` 等包管理器，自动把发行版、权限和软件安装建议注入系统提示词；也可通过 `system_info` 工具随时查询
- **安全设计**：路径沙箱（仅限工作目录）、shell 命令逐条确认、步数上限、上下文自动裁剪
- **Claude Code 风格界面**：暖橙色 `weiguo` 字标横幅、旋转星芒思考动画（`✻ 思考中… (3s · Ctrl+C 中断)`）、流式输出、灰色思考过程
- **交互命令**：`/help` `/reset` `/think` `/model` `/key` `/exit`
- **极简依赖**：只需 `requests`，其余全部标准库

## 📋 环境要求

- Python 3.8+，`pip install -r requirements.txt`
- 本地模型：Ollama（可选），推荐 `qwen3:1.7b`（约 1.4 GB，纯 CPU 也能跑）
- 云端模型：DeepSeek API Key（可选）

## 🚀 快速开始

### 1. 获取代码

```bash
git clone https://github.com/weiguo-zhu/weiguo-agent.git
cd weiguo-agent
pip install -r requirements.txt
cp config.example.json config.json     # 个人配置（config.json 已在 .gitignore 中，不会进 git）
chmod +x weiguo.py
```

### 2. 准备模型（二选一或都配）

**本地 Ollama**（[安装 Ollama](https://ollama.com/download)）：

```bash
ollama pull qwen3:1.7b
```

**DeepSeek API Key**（模型名以 `deepseek` 开头时使用），任选一种方式：

```bash
export DEEPSEEK_API_KEY=sk-xxxx                      # 环境变量
cp .env.example .env && chmod 600 .env               # 或在 .env 里写 DEEPSEEK_API_KEY=sk-xxxx
```

也可以在交互模式里输入 `/key sk-xxxx`（会保存到 `config.json`，权限自动设为 600），或启动时加 `--key sk-xxxx`。

### 3. 运行

```bash
./weiguo.py                                            # 交互模式（默认本地 qwen3:1.7b）
./weiguo.py "统计当前目录有多少个 py 文件"              # 单次任务（本地模型）
./weiguo.py --model deepseek-chat "帮我重构 utils.py"   # 单次任务（DeepSeek）
./weiguo.py --workdir ~/myproject                      # 指定工作目录
./weiguo.py --model qwen3:4b                           # 临时换本地模型
./weiguo.py --yes "..."                                # 自动允许所有 shell 命令（危险，慎用）
./weiguo.py --no-approve "..."                         # 拒绝所有 shell 命令
```

可选：装成全局命令，之后任意目录直接敲 `weiguo`：

```bash
sudo ln -s "$PWD/weiguo.py" /usr/local/bin/weiguo
```

> 纯 CPU 老机器跑本地模型较慢（1.7B 约 4 token/s，首轮 prefill 约 1 分钟，后续步骤因前缀缓存约 10 秒）；复杂任务建议直接用 DeepSeek。

## 🛠️ 工具

| 工具 | 说明 |
|---|---|
| `list_dir(path=".")` | 列出目录内容 |
| `make_dir(path)` | 创建目录（含父目录，已存在不报错） |
| `read_file(path, start_line=1, max_lines=400)` | 读取文本文件，返回带行号内容 |
| `write_file(path, content)` | 创建或覆盖文本文件 |
| `edit_file(path, old_text, new_text)` | 精确替换一处文本（`old_text` 须与文件内容完全一致且唯一） |
| `run_shell(command, timeout=60)` | 在工作目录执行 shell 命令（默认逐条确认） |
| `system_info()` | 探测当前 Linux 发行版、内核架构、可用包管理器（apt/dnf/pacman/zypper/apk/flatpak/snap 等）、当前权限及推荐的软件安装方式 |
| `open_url(url="")` | 在桌面浏览器中打开网址（`url` 留空则打开新标签页）；以 root 运行时会自动切换到图形桌面用户启动 Firefox/Chrome 等浏览器 |

系统提示词会自动附上工作目录下真实存在的文件夹清单，减少小模型写错目录名；路径解析支持 `Desktop` → `桌面` 的别名。

## ⌨️ 交互命令

| 命令 | 作用 |
|---|---|
| `/help` | 显示帮助 |
| `/reset` | 清空对话历史 |
| `/think` | 切换思考模式（开启后灰色显示推理过程）；也可在输入里写 `/no_think` 临时关闭 |
| `/model deepseek-chat` | 切换模型（或 `/model qwen3:1.7b` 切回本地） |
| `/key sk-xxxx` | 设置并保存 DeepSeek API Key |
| `/exit` | 退出 |

## ⚙️ 配置（config.json）

| 字段 | 默认值 | 说明 |
|---|---|---|
| `host` | `http://127.0.0.1:11434` | Ollama 地址 |
| `model` | `qwen3:1.7b` | 默认模型；`deepseek-*` 自动走 DeepSeek |
| `num_ctx` | `4096` | 本地模型上下文长度 |
| `num_thread` | `4` | CPU 推理线程数 |
| `temperature` | `0.2` | 采样温度 |
| `think` | `false` | 是否开启思考模式（qwen3 等） |
| `max_steps` | `20` | 单任务最大工具调用步数 |
| `max_history_chars` | `24000` | 历史消息上限（超出后丢弃最旧消息） |
| `approve_shell` | `true` | shell 命令是否逐条确认 |
| `deepseek_base_url` | `https://api.deepseek.com` | DeepSeek API 地址（也可用 `DEEPSEEK_BASE_URL` 覆盖） |
| `deepseek_model` | `deepseek-chat` | 默认 DeepSeek 模型 |
| `deepseek_api_key` | 空 | 也可用环境变量 `DEEPSEEK_API_KEY` 或 `.env` |

## 🧠 工作原理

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

## 📁 项目结构

```
weiguo-agent/
├── weiguo.py          # 主程序：agent 循环、双后端客户端、流式输出、思考动画、上下文裁剪
├── tools.py           # 8 个工具 + Linux 发行版探测 + 路径沙箱
├── config.example.json
├── config.json        # 本地配置（.gitignore 排除）
├── .env.example
├── requirements.txt
├── LICENSE
├── assets/            # Logo：logo.png / logo-light.png / logo.svg / logo-light.svg
│   └── make_logo.py   # 重新生成 logo：python3 assets/make_logo.py
└── README.md
```

## 🔐 安全说明与免责声明

- 路径沙箱只约束文件类工具；`run_shell` 一旦被批准，命令将以当前用户权限执行，可访问系统任意位置，请仔细确认后再允许。
- 模型（尤其是小参数本地模型）可能犯错或产生幻觉，执行删除、覆盖、安装软件等操作前请自行核对。
- API Key 仅保存在本地（`.env` / `config.json` / `~/.git-credentials`），不会上传；`config.json` 和 `.env` 已加入 `.gitignore`。
- 本项目仅供学习与个人使用，按 MIT 协议“按原样”提供，不附带任何担保。

## 🤝 贡献

欢迎提 Issue 和 PR！改代码前建议先开 Issue 说明想法；提交前用 `python3 -m py_compile weiguo.py tools.py` 做一次编译检查。

## 📄 许可证

[MIT](LICENSE) © 2026 Way-Kwok Chu
