# 🎀 DSH Web-Chat Agent (基于 LangChain 的多引擎融合与记忆型 TUI Agent)

> 一个拥有**复古像素马赛克界面**的极客终端助手，支持多引擎联网搜索、网页抓取，并具备**跨会话的长期记忆**能力。

## ✨ 核心特性

- 🎨 **复古像素 TUI 界面**：基于 `Rich` 库纯手写，采用色块渲染出马赛克风格，提供粉嫩平滑的终端交互体验。
- 🔍 **多后端搜索融合**：手写 `hybrid_web_search` 工具，同时并发请求 `DeepSeek 官方 API` 与 `DuckDuckGo`，并对结果进行去重与合并，提高信息召回率。
- 🌐 **网页正文抓取**：内置 `web_fetch` 工具，基于 `BeautifulSoup` 实现网页文本提取与清洗。
- 🧠 **长期记忆功能**：通过本地 `agent_memory.json` 存储机制，Agent 能够跨会话记住用户的身份、偏好与要求，真正做到“越用越懂你”。
- 🤖 **意图自动路由**：基于 `LangChain AgentExecutor`，大模型自动判断当前问题是否需要调用工具、调用哪个工具。

## 🛠️ 技术栈

- **Agent 框架**：LangChain (v0.3.x 稳定版)
- **大语言模型**：DeepSeek (完美兼容 OpenAI 接口，支持 API 反代)
- **终端渲染**：Rich
- **网页解析**：BeautifulSoup4
- **搜索引擎**：DDGS / DeepSeek Search API

## 📁 项目结构

```text
homeworkcode/
├── main.py                     # 程序入口
├── requirements.txt            # 项目依赖
├── presets/web-chat/           # dsh preset 机制对照配置
├── src/
│   ├── agent/
│   │   └── loop.py             # Agent 核心驱动与 Prompt 注入
│   ├── tui/
│   │   └── app.py              # 粉色像素风 TUI 界面
│   └── web_search/
│       └── tools.py            # 搜索、抓取、记忆工具集
└── web_app.py                  # (可选) 基于 Streamlit 的网页版前端
🚀 快速启动
克隆项目并进入目录

bash
git clone https://github.com/Faye-lira/homeworkcode.git
cd homeworkcode
创建并激活虚拟环境

bash
python3 -m venv venv
source venv/bin/activate  # Windows 系统请使用 .\venv\Scripts\activate
安装依赖

bash
pip install -r requirements.txt
配置环境变量
将 .env.example 复制为 .env，并填入你的真实 API Key：

env
DEEPSEEK_API_KEY=sk-your_api_key_here
DEEPSEEK_BASE_URL=https://api.deepseek.com/v1
启动 Agent

bash
python main.py
