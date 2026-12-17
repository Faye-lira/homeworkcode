import sys
import os
import json

# 确保能找到 src 模块
sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.text import Text
from rich.align import Align
import rich.box
from src.agent.loop import AgentLoop
from src.web_search.tools import MEMORY_FILE

console = Console()

# 全局粉色系调色板
PINK_MAIN = "#FF69B4"    # 亮粉色
PINK_LIGHT = "#FFB6C1"   # 浅粉色

def get_mosaic_kitty() -> Text:
    """绘制马赛克色块像素画（参考拼豆图纸）"""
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
        'G': '#4E342E', 'h': '#795548', 'P': '#F8BBD0', 'F': '#F06292', 'M': '#B71C1C',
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
    banner.append("DeepSeek-V4-Flash\n", style="bold #00CED1") 
    banner.append("🛠️ 核心能力: ", style="dim")
    banner.append("多引擎融合搜索 & 网页抓取 & 代码执行\n", style="white")
    banner.append("💡 操作提示: ", style="dim")
    banner.append("输入 /help 查看指令，输入 /exit 退出\n", style="bold red")
    
    return Panel(
        Align.center(banner),
        border_style=f"bold {PINK_LIGHT}",
        box=rich.box.ROUNDED, 
        padding=(1, 4),
        title="[bold #FF69B4]DSH Agent[/bold #FF69B4]", 
        subtitle="[dim]Powered by LangChain[/dim]"
    )

def main():
    os.system('cls' if os.name == 'nt' else 'clear')
    console.print(get_welcome_panel())
    
    try:
        agent = AgentLoop()
    except Exception as e:
        console.print(f"[bold red]初始化 Agent 失败，请检查 .env 配置: {e}[/bold red]")
        return

    while True:
        try:
            console.print("\n[bold #FF69B4]小主 > [/bold #FF69B4]", end="")
            user_input = input().strip()
            
        except (EOFError, KeyboardInterrupt):
            user_input = "/exit"
            
        if not user_input:
            continue

        # 🚀 创新点：拦截内置快捷指令
        if user_input == "/exit":
            bye_text = Text("\n🎀 拜拜啦，期待下次再见！ ( ˘ ³˘)♥ \n", style=f"bold {PINK_MAIN}", justify="center")
            bye_panel = Panel(bye_text, border_style=PINK_LIGHT, box=rich.box.ROUNDED, padding=(1, 4))
            console.print("\n", bye_panel, "\n")
            break
            
        elif user_input == "/help":
            help_text = Text("\n✨ 小主，这是我的超能力清单：\n", style=f"bold {PINK_MAIN}")
            help_text.append("  1. 🔍 联网搜索 (多引擎融合)\n", style="white")
            help_text.append("  2. 🌐 网页抓取 (获取网页正文)\n", style="white")
            help_text.append("  3. 🧠 长期记忆 (跨会话记住你的喜好)\n", style="white")
            help_text.append("  4. 💻 代码执行 (帮你在服务器上跑 Python)\n", style="white")
            console.print(Panel(help_text, border_style=PINK_LIGHT, box=rich.box.ROUNDED))
            continue
            
        elif user_input == "/memory":
            if os.path.exists(MEMORY_FILE):
                try:
                    with open(MEMORY_FILE, "r", encoding="utf-8") as f:
                        mem = json.load(f)
                    console.print(Panel(f"🧠 当前脑海中的记忆：\n{json.dumps(mem, ensure_ascii=False, indent=2)}", title="记忆库", border_style=PINK_LIGHT))
                except:
                    console.print("[dim]读取记忆库失败。[/dim]")
            else:
                console.print("[dim]记忆库目前是空的。[/dim]")
            continue
            
        elif user_input == "/clear":
            os.system('cls' if os.name == 'nt' else 'clear')
            console.print(get_welcome_panel())
            continue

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