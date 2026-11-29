import os
import httpx
from bs4 import BeautifulSoup
from ddgs import DDGS
from langchain_core.tools import tool

# 工具 1：多后端融合搜索
@tool
def hybrid_web_search(query: str) -> str:
    """当需要查询最新新闻、实时天气、或者你不确定的信息时，使用此工具进行联网搜索。"""
    results = []
    
    # 后端 1：DuckDuckGo (免费开源)
    try:
        ddg_res = DDGS().text(query, max_results=3)
        for r in ddg_res:
            results.append(f"[DDG] {r.get('title')} - {r.get('href')}\n摘要: {r.get('body')}")
    except Exception as e:
        pass

    # 后端 2：DeepSeek 官方 API
    try:
        api_key = os.environ.get("DEEPSEEK_API_KEY")
        base_url = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
        resp = httpx.post(f"{base_url}/v1/tools/search", headers={"Authorization": f"Bearer {api_key}"}, json={"query": query, "count": 3}, timeout=10.0)
        if resp.status_code == 200:
            for r in resp.json().get("results", []):
                results.append(f"[DeepSeek] {r.get('title')} - {r.get('url')}\n摘要: {r.get('summary')}")
    except Exception:
        pass

    if not results:
        return "搜索未找到结果。"
    
    # 简单的融合去重逻辑（这里你自己可以再加点高级排序）
    return "\n\n".join(results[:6])

# 工具 2：网页正文抓取
@tool
def web_fetch(url: str) -> str:
    """当用户提供一个具体的 URL 链接，或者你需要阅读某个网页的具体内容时，使用此工具。"""
    try:
        headers = {"User-Agent": "Mozilla/5.0"}
        resp = httpx.get(url, headers=headers, timeout=10.0)
        soup = BeautifulSoup(resp.text, "html.parser")
        for script in soup(["script", "style"]):
            script.decompose()
        text = soup.get_text(separator="\n")
        lines = (line.strip() for line in text.splitlines())
        return '\n'.join(line for line in lines if line)[:3000]
    except Exception as e:
        return f"抓取网页失败: {str(e)}"