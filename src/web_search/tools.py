import os
import json
import io
import contextlib
import httpx
from bs4 import BeautifulSoup
from ddgs import DDGS
from langchain_core.tools import tool

MEMORY_FILE = "agent_memory.json"

@tool
def remember_preference(preference: str) -> str:
    """保存用户的长期偏好。当用户告诉你他的称呼、喜好、习惯等个人信息时，请务必调用此工具。"""
    print(f"\n🧠 [记忆触发] 正在写入长期记忆: {preference}")
    memory = []
    if os.path.exists(MEMORY_FILE):
        try:
            with open(MEMORY_FILE, 'r', encoding='utf-8') as f:
                memory = json.load(f)
        except:
            pass
    if preference not in memory:
        memory.append(preference)
        with open(MEMORY_FILE, 'w', encoding='utf-8') as f:
            json.dump(memory, f, ensure_ascii=False, indent=2)
        return f"✅ 已成功记在心里啦：{preference}"
    return "这个我已经记住啦，不用再提醒了哦。"

@tool
def web_search(query: str) -> str:
    """当需要查询最新新闻、实时天气、或者你不确定的信息时，使用此工具进行联网搜索。"""
    results = []
    print(f"\n🔍 [工具调用: web-search] 正在多引擎融合搜索: {query} ...")
    
    try:
        ddg_res = DDGS().text(query, max_results=3)
        for r in ddg_res:
            results.append(f"[DDG] {r.get('title')} - {r.get('href')}\n摘要: {r.get('body')}")
        print(f"   ├── DuckDuckGo 返回 {len(ddg_res)} 条结果")
    except Exception as e:
        print(f"   ├── DuckDuckGo 搜索失败: {e}")

    try:
        api_key = os.environ.get("DEEPSEEK_API_KEY")
        base_url = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
        resp = httpx.post(f"{base_url}/v1/tools/search", headers={"Authorization": f"Bearer {api_key}"}, json={"query": query, "count": 3}, timeout=10.0)
        if resp.status_code == 200:
            for r in resp.json().get("results", []):
                results.append(f"[DeepSeek] {r.get('title')} - {r.get('url')}\n摘要: {r.get('summary')}")
            print(f"   ├── DeepSeek 返回成功")
    except Exception:
        pass

    if not results:
        return "搜索未找到结果。"
    return "\n\n".join(results[:6])

@tool
def web_fetch(url: str) -> str:
    """当用户提供一个具体的 URL 链接，或者你需要阅读某个网页的具体内容时，使用此工具。"""
    print(f"\n🌐 [工具调用: web-fetch] 正在抓取网页正文: {url} ...")
    try:
        headers = {"User-Agent": "Mozilla/5.0"}
        resp = httpx.get(url, headers=headers, timeout=10.0)
        soup = BeautifulSoup(resp.text, "html.parser")
        for script in soup(["script", "style"]):
            script.decompose()
        text = soup.get_text(separator="\n")
        lines = (line.strip() for line in text.splitlines())
        result = '\n'.join(line for line in lines if line)[:3000]
        print(f"   └── 成功提取 {len(result)} 个字符。")
        return result
    except Exception as e:
        return f"抓取网页失败: {str(e)}"

@tool
def run_python_code(code: str) -> str:
    """当遇到复杂的数学计算、数据处理、或需要验证逻辑时，使用此工具在本地运行 Python 代码。"""
    print(f"\n💻 [工具调用: run_python_code] 正在执行代码...")
    output = io.StringIO()
    try:
        with contextlib.redirect_stdout(output):
            exec(code, {"__builtins__": __builtins__})
        result = output.getvalue().strip()
        return result if result else "代码执行成功，但无输出内容。"
    except Exception as e:
        return f"代码执行报错: {str(e)}"