import sys
import os

# 确保能找到 src 模块
sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.text import Text
from rich.align import Align
import rich.box
from src.agent.loop import AgentLoop

console = Console()

# 全局粉色系调色板
PINK_MAIN = "#FF69B4"    # 亮粉色
PINK_LIGHT = "#FFB6C1"   # 浅粉色

def get_mosaic_kitty() -> Text:
    """绘制马赛克色块像素画（参考拼豆图纸）"""
    # G:深棕, h:浅棕, P:浅粉, F:亮粉, M:暗红
    pattern = [
        "....GGGG..GGGG....",
        "...GGhhGGGGhhGG...",
        "..GGhhhhhhhhhhGG..",
        "..GGGGGGGGGGGGGG..",
        ".GGPPFFFFFFFFPPGG.",
        ".GPFFMMFFFFFFMMFG.",
        ".GPFFFFFFFFFFFFPG.",
        "..GGFFFFFFFFFFFFG.",
        "...GGGGGGGGGGGGG..",
        "....GGGGGGGGGG....",
    ]
    color_map = {
        'G': '#4E342E', # 深棕
        'h': '#795548', # 中棕
        'P': '#F8BBD0', # 浅粉
        'F': '#F06292', # 亮粉
        'M': '#B71C1C', # 暗红
    }
    text = Text()
    for row in pattern:
        for char in row:
            if char == '.':
                text.append("  ")
            else:
                color = color_map.get(char, '#FFFFFF')
                text.append("  ", style=f"on {color}")
        text.append("\n")
    return text

def get_welcome_panel() -> Panel:
    """构建启动面板"""
    banner = Text()
    
    banner.append(get_mosaic_kitty())
    banner.append("\n")

    banner.append("✨ 欢迎使用我的 Agent ✨\n", style="bold white")
    banner.append("──────────────────────────\n", style="dim")
    
    banner.append("🤖 驱动模型: ", style="dim")
    banner.append("DeepSeek-V4-Pro\n", style="bold #00CED1") 
    
    banner.append("🛠️ 核心能力: ", style="dim")
    banner.append("多引擎融合搜索 & 网页抓取\n", style="white")
    
    banner.append("💡 操作提示: ", style="dim")
    banner.append("随时输入 /exit 优雅退出\n", style="bold red")
    
    return Panel(
        Align.center(banner),
        border_style=f"bold {PINK_LIGHT}",
        box=rich.box.ROUNDED, 
        padding=(1, 4),
        title="[bold #FF69B4]DSH Agent[/bold #FF69B4]", 
        subtitle="[dim]Powered by LangChain[/dim]"
    )

def main():
    # 清屏
    os.system('cls' if os.name == 'nt' else 'clear')
    
    # 打印启动框
    console.print(get_welcome_panel())
    
    try:
        agent = AgentLoop()
    except Exception as e:
        console.print(f"[bold red]初始化 Agent 失败，请检查 .env 配置: {e}[/bold red]")
        return

    while True:
        try:
            # 💡 优化点：使用 console.print 打印提示符，再用原生的 input() 接收输入
            # 这样终端本地的行编辑功能会接管退格，再也不会卡顿吞字了
            console.print("\n[bold #FF69B4]小主 > [/bold #FF69B4]", end="")
            user_input = input().strip()
            
        except (EOFError, KeyboardInterrupt):
            user_input = "/exit"
            
        if not user_input:
            continue
            
        if user_input == "/exit":
            # 优雅退出提示框
            bye_text = Text("\n🎀 拜拜啦，期待下次再见！ ( ˘ ³˘)♥ \n", style=f"bold {PINK_MAIN}", justify="center")
            bye_panel = Panel(bye_text, border_style=PINK_LIGHT, box=rich.box.ROUNDED, padding=(1, 4))
            console.print("\n", bye_panel, "\n")
            break

        # 工具执行状态（思考与爬取）
        tool_status = Text()

        def on_tool_action(tool_name: str, msg: str):
            if tool_name == "web_search":
                tool_status.append(f"\n  🌸 [思考中] 正在同时询问多个搜索引擎以获取最新信息...\n", style=f"italic {PINK_MAIN}")
                tool_status.append(f"  🔍 [执行中] {msg}\n", style="bold yellow")
            elif tool_name == "web_fetch":
                tool_status.append(f"\n  🌐 [执行中] 正在抓取并解析网页正文: {msg}\n", style="bold cyan")
            else:
                tool_status.append(f"\n  ✨ {msg}\n", style=f"bold {PINK_MAIN}")

        with Live(tool_status, console=console, refresh_per_second=6, transient=True) as live:
            try:
                reply = agent.chat(user_input, tui_callback=on_tool_action)
            except Exception as e:
                reply = f"[bold red]出错了：{e}[/bold red]"

        # 最终助理回复面板
        console.print(Panel(
            reply, 
            title=f"[bold {PINK_MAIN}]🌸 助理回复 🌸[/bold {PINK_MAIN}]", 
            border_style=PINK_LIGHT,
            box=rich.box.ROUNDED
        ))

if __name__ == "__main__":
    main()