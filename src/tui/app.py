import sys
import os

# 确保能找到 src 模块
sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.text import Text
from src.agent.loop import AgentLoop

console = Console()

def main():
    console.print(Panel.fit(
        "[bold cyan]DSH Web-Chat Agent[/bold cyan]\n"
        "[dim]支持多搜索引擎融合 (DeepSeek + DuckDuckGo) 与 网页内容抓取[/dim]\n"
        "输入问题开始对话，输入 [bold red]/exit[/bold red] 退出。",
        border_style="blue",
    ))
    
    try:
        agent = AgentLoop()
    except Exception as e:
        console.print(f"[bold red]初始化 Agent 失败，请检查 .env 配置: {e}[/bold red]")
        return

    while True:
        try:
            # 获取用户输入
            user_input = console.input("\n[bold cyan]你 > [/bold cyan]").strip()
        except (EOFError, KeyboardInterrupt):
            console.print("\n[dim]再见！[/dim]")
            break
            
        if not user_input:
            continue
        if user_input == "/exit":
            console.print("[dim]退出 Agent。[/dim]")
            break

        # 用于显示工具调用状态的文本对象
        tool_status = Text()

        # 统一的状态回调函数
        def on_tool_action(tool_name: str, msg: str):
            icon = "🔍" if tool_name == "web_search" else "🌐"
            tool_status.append(f"\n  {icon} 正在执行 {tool_name}：{msg}\n", style="bold yellow")

        # 使用 Live 渲染动态状态（transient=True 表示回答输出后清除状态栏）
        with Live(tool_status, console=console, refresh_per_second=4, transient=True) as live:
            try:
                reply = agent.chat(user_input, tui_callback=on_tool_action)
            except Exception as e:
                reply = f"[bold red]出错了：{e}[/bold red]"

        # 打印最终的助手回复面板
        console.print(Panel(reply, title="[bold green]助手[/bold green]", border_style="green"))


if __name__ == "__main__":
    main()