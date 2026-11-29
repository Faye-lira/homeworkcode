# DSH Web-Chat Agent (基于多引擎融合与网页抓取的TUI Agent)

本项目为实验四作业：实现一个支持命令行聊天交互（TUI）的最小形态 Agent。项目着重实现了 `web-search` (多后端融合) 与 `web-fetch` (网页正文抓取) 工具，并接入了 DeepSeek 大模型。

## ✨ 核心特性
1. **TUI 交互界面**：使用 `rich` 库实现流式状态渲染，清晰展示工具调用过程（搜索/抓取）与最终回答。
2. **Web-Search 多后端融合**：自定义 `WebSearchHub` 调度器，支持 DeepSeek 官方搜索 API 与 DuckDuckGo 免费搜索。默认采用 Hybrid 策略，对两路结果进行 URL 去重合并。
3. **Web-Fetch 网页解析**：集成 `BeautifulSoup` 提取网页正文，并进行清洗截断，防止撑爆上下文。
4. **意图自动路由**：Agent 自动识别用户输入，包含链接时触发 Fetch，包含关键词时触发 Search。
5. **API 反代支持**：支持通过配置 `.env` 中的 `DEEPSEEK_BASE_URL` 来使用 agent2api 等代理服务。

## 🛠️ 快速启动
1. 克隆仓库并进入目录：
   ```bash
   git clone <你的仓库地址>
   cd my-project
2.创建并激活虚拟环境：

bash
python3 -m venv venv
source venv/bin/activate
3.安装依赖：

bash
pip install -r requirements.txt
4.配置环境变量：
复制 .env.example 为 .env，填入你的 API Key。

env
DEEPSEEK_API_KEY=sk-xxxxxx
DEEPSEEK_BASE_URL=https://api.deepseek.com
SEARCH_STRATEGY=hybrid
5.运行 TUI 程序：

python3 main.py

运行结果截图：
<img width="959" height="1020" alt="3b2677218587c99745c2dbf6cc72bd34" src="https://github.com/user-attachments/assets/5565f697-dd93-4ff2-a0e5-7c6760418931" />
