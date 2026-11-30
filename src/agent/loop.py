import os
import json
from langchain_openai import ChatOpenAI
from langchain.agents import AgentExecutor, create_tool_calling_agent
from langchain_core.prompts import ChatPromptTemplate
# 确保导入了新增的 run_python_code
from src.web_search.tools import hybrid_web_search, web_fetch, remember_preference, run_python_code, MEMORY_FILE

class AgentLoop:
    def __init__(self):
        base_url = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1")
        api_key = os.environ.get("DEEPSEEK_API_KEY")
        
        self.llm = ChatOpenAI(
            model="deepseek-chat",
            api_key=api_key,
            base_url=base_url,
            temperature=0.3
        )
        
        # 将 run_python_code 加入到工具箱
        self.tools = [hybrid_web_search, web_fetch, remember_preference, run_python_code]
        
        # 1. 启动时：读取本地长期记忆文件
        memory_text = ""
        if os.path.exists(MEMORY_FILE):
            try:
                with open(MEMORY_FILE, 'r', encoding='utf-8') as f:
                    mem_list = json.load(f)
                    if mem_list:
                        memory_text = "\n".join([f"- {m}" for m in mem_list])
            except Exception as e:
                print(f"读取记忆文件失败: {e}")
                
        # 2. 将记忆注入到系统 Prompt 中
        system_prompt = (
            "你是一个强大的极客助手。你可以使用工具来搜索、抓取网页、执行 Python 代码。\n"
            "当用户告诉你他的个人偏好、称呼或习惯时，请务必调用 `remember_preference` 工具将其保存。\n"
            "遇到数学计算或数据处理问题时，请调用 `run_python_code` 来获取精确结果。\n\n"
        )
        if memory_text:
            system_prompt += f"【⚠️ 核心：以下是关于该用户的长期记忆，请在回答时严格遵守并利用这些信息】：\n{memory_text}\n"

        prompt = ChatPromptTemplate.from_messages([
            ("system", system_prompt),
            ("human", "{input}"),
            ("placeholder", "{agent_scratchpad}"),
        ])
        
        agent = create_tool_calling_agent(self.llm, self.tools, prompt)
        
        self.executor = AgentExecutor(
            agent=agent, 
            tools=self.tools, 
            verbose=True, 
            handle_parsing_errors=True
        )

    def chat(self, user_input: str, tui_callback=None) -> str:
        if tui_callback:
            tui_callback("Agent", "正在结合长期记忆进行思考...")

        try:
            response = self.executor.invoke({"input": user_input})
            return response["output"]
        except Exception as e:
            return f"Agent 运行出错: {str(e)}"