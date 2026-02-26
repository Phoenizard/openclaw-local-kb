# openclaw-local-kb

[OpenClaw](https://github.com/openclaw) 插件，让 AI Bot 能够语义搜索你的本地文件 —— 研究论文、实验记录、代码和个人笔记。

独立插件项目，模仿 [openclaw-claude-code](../openclaw-claude-code) 的结构。**不修改 OpenClaw 源码。**

---

## 工作原理

```
用户提问 → Bot 调用 kb_search → 问题被向量化 → LanceDB 余弦搜索 → 返回相关文本块 → Bot 回答
```

两个独立组件：

| 组件 | 语言 | 职责 |
|------|------|------|
| `ingest/kb_ingest.py` | Python | 一次性摄入：切分文件 → 生成向量 → 写入 LanceDB |
| `index.ts` + `src/` | TypeScript | OpenClaw 插件：运行时注册 `kb_search` 工具 |

两者共享同一个 LanceDB 目录 `~/.openclaw/kb/lancedb`，与对话记忆完全隔离。

---

## 环境要求

- OpenClaw 已安装并运行
- Node.js ≥ 18
- Python ≥ 3.10
- OpenAI API Key（用于 `text-embedding-3-small` 向量化）

> **计划中**：支持 Ollama 本地向量模型（`nomic-embed-text`），彻底摆脱 OpenAI 依赖。

---

## 安装步骤

### 1. 安装依赖

```bash
cd ~/Workplace/BotSpace/openclaw-local-kb
npm install
pip install -r ingest/requirements.txt
```

### 2. 设置 OpenAI API Key

```bash
# 添加到 ~/.zshrc 或 ~/.bashrc
export OPENAI_API_KEY="sk-proj-..."
```

### 3. 安装插件

```bash
openclaw plugins install -l ~/Workplace/BotSpace/openclaw-local-kb
```

### 4. 配置 `~/.openclaw/openclaw.json`

在 `plugins.entries` 下添加：

```jsonc
{
  "plugins": {
    "entries": {
      "local-kb": {
        "enabled": true,
        "config": {
          "openaiApiKey": "${OPENAI_API_KEY}"
        }
      }
    }
  }
}
```

可选配置项：`dbPath`（数据库路径）、`embeddingModel`（向量模型）、`defaultLimit`（默认返回结果数）。

### 5. 重启 Gateway

```bash
openclaw gateway restart
```

---

## 摄入文件

使用插件前需先运行摄入脚本。支持三个知识域：

| Domain | 内容 |
|--------|------|
| `research` | 研究项目、论文、实验记录 |
| `projects` | 竞赛 / Kaggle / 工程项目 |
| `personal` | 博客、学习笔记、手册 |

### 完整摄入命令

```bash
# 研究项目
python ingest/kb_ingest.py --source ~/Workplace/SIR-SID --domain research
python ingest/kb_ingest.py --source ~/Workplace/WettingDynamic --domain research
python ingest/kb_ingest.py --source ~/Workplace/Efficient-SAV --domain research

# 工程 / 竞赛项目
python ingest/kb_ingest.py --source ~/Workplace/MainPowerGrid --domain projects
python ingest/kb_ingest.py --source ~/Workplace/2024MathorCup --domain projects
python ingest/kb_ingest.py --source ~/Workplace/Kaggle --domain projects

# 个人文档（用 --exclude 排除敏感文件夹）
python ingest/kb_ingest.py --source ~/Documents/Blog --domain personal
python ingest/kb_ingest.py --source ~/Documents/Study\ Materials --domain personal
python ingest/kb_ingest.py --source ~/Documents/Personal\ Documents --domain personal --exclude "Security Codes"

# 查看已摄入状态
python ingest/kb_ingest.py --status

# 预览模式（不写入数据库）
python ingest/kb_ingest.py --source ~/Workplace/SIR-SID --domain research --dry-run

# 重新摄入（覆盖已有数据）
python ingest/kb_ingest.py --source ~/Workplace/SIR-SID --domain research --rebuild
```

### 增量摄入

重复执行同一命令是安全的。已索引的 chunk（通过 `source + chunk_id` 匹配）会自动跳过，只处理新增内容。

### 断点续传

每嵌入 50 个 chunk 后立即写入 LanceDB。中途中断不会丢失已完成的数据，下次运行会从断点继续。

---

## 支持的文件类型

| 扩展名 | 切分策略 |
|--------|---------|
| `.md`、`.rst` | 按 H1/H2/H3 标题切分 |
| `.py` | 按顶层 `def` / `class` 切分 |
| `.pdf` | 提取文本，按段落切分 |
| `.ipynb` | 每个 cell 一个 chunk |
| `.txt` | 按段落切分 |

二进制文件（`.hdf5`、`.h5`、`.pkl`、图片等）和系统目录（`.git`、`node_modules`、`__pycache__` 等）自动跳过。

---

## 磁盘占用与费用

| 指标 | 数值 |
|------|------|
| 每个 chunk 存储 | ~6 KB（1536 维 float32 向量 + 文本） |
| ~2500 个 chunk（一个项目） | ~20 MB |
| 全部项目摄入后 | ~50–100 MB |
| 摄入费用（2500 个 chunk） | ~$0.01 |
| 每次搜索查询 | ~$0.000001 |

---

## 在 Slack 中使用

Bot 在需要时会自动调用 `kb_search`。也可以直接提问：

```
SIR-SID Exp 10 用了哪些超参数？
RelaxSAV 的稳定性条件是什么？
prewetting solver 里 compute_gamma 的物理含义？
MathorCup 里我用的 LSTM 结构是什么？
```

---

## 项目结构

```
openclaw-local-kb/
├── index.ts                  # 插件入口 — 注册 kb_search 工具
├── src/
│   ├── embeddings.ts         # OpenAI embedding 封装
│   ├── lancedb-client.ts     # LanceDB 读取 / 搜索客户端
│   └── kb-search.ts          # kb_search 工具定义
├── ingest/
│   ├── kb_ingest.py          # 摄入 CLI 脚本
│   └── requirements.txt
├── openclaw.plugin.json      # 插件元数据
├── package.json
└── README.md
```

---

## 常见问题

**"Knowledge base table not found"** → 先运行摄入脚本。

**"No OpenAI API key found"** → 设置 `OPENAI_API_KEY` 环境变量，或在插件配置里填写 `openaiApiKey`。

**插件未加载**
```bash
openclaw plugins doctor
openclaw gateway logs
```

---

## 卸载

```bash
# 删除知识库数据
rm -rf ~/.openclaw/kb/

# 卸载插件
openclaw plugins uninstall local-kb

# 从 ~/.openclaw/openclaw.json 中移除 "local-kb" 条目

# 重启 gateway
openclaw gateway restart
```

插件源码不受影响。

---

## 后续计划

- [ ] 支持 Ollama 本地向量模型（`nomic-embed-text`），彻底离线
- [ ] BM25 关键词搜索作为离线备选方案
- [ ] 文件变更时自动触发重新摄入（文件监听）
- [ ] `--exclude-pattern` glob 模式支持
