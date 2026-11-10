# 要件（Yaojian）

可信的中国法条检索核心，作为长期路线图的第一层：

1. **法条检索**（本项目）：稠密向量 + 词法稀疏向量（jieba + crc32，Qdrant
   端 IDF）+ RRF 融合 + bge-reranker 重排。
2. **要件图谱**：按请求权检索的思路，案件事实 → 请求权基础（谁向谁请求什么）
   → 规范依据（判断前从语料库核验取得）→ 构成要件 → 事实涵摄（事实逐条归入
   要件的哪一部分、支持或否定）→ 审查状态 → 抗辩审查（同一套子链条）→
   初步法律结论（程序按状态确定性汇总）。输出带 `schema_version`（当前为 "2"）。
3. **MCP server**：对外暴露检索与图谱能力。

## 为什么重写

旧项目（Legal_Risk_Check）定位出检索极差的根因：
`langchain_openai.OpenAIEmbeddings` 默认 `check_embedding_ctx_length=True`，
会把 tiktoken 的 **token ID 序列**（而不是文本）发给 SiliconFlow 的
bge-m3，于是整个索引的向量本身就没有语义（稠密 Recall 约 0.075；改用
正确文本后抽样即达 0.58）。同时旧的融合顺序把稠密结果排在 BM25 之前并
截断，BM25 实际从未影响输出。本项目不依赖 LangChain，并通过类型断言 +
`doctor` 抽检 + 索引清单（manifest）让这类失效**不可能发生或必然可见**。

## MCP

提供 stdio MCP server（`python -m yaojian mcp`）。宿主配置示例：

```json
{
  "mcpServers": {
    "yaojian": {
      "command": "D:\\Projects\\Yaojian\\.venv\\Scripts\\python.exe",
      "args": ["-X", "utf8", "-m", "yaojian", "mcp"],
      "cwd": "D:\\Projects\\Yaojian"
    }
  }
}
```

工具：`search_statutes`（法条检索）、`verify_citation`（引用核验，无 LLM）、
`analyze_claim`（要件图谱初步分析）。

## 本地查看器

`python -m yaojian web`（默认 http://127.0.0.1:8000，仅绑定本机）：要件分析
（Mermaid 图 + 要件表 + 事实原文）、法条检索、引用核验三个页面。后端直接调用
上面三个 MCP 工具函数，网页与 MCP 宿主看到的结果一致。示例题只取自开发集。
Mermaid 从 jsDelivr 加载（固定 11.4.1，`securityLevel: strict`），离线时只显示源码。

## 快速开始

见 [AGENTS.md](AGENTS.md)。一句话：建 venv、`pip install -e .[dev]`、填
`.env`、`python -m yaojian index`、然后 `search` / `eval`。
