import os
import json
from langchain_openai import ChatOpenAI
from langchain.agents import AgentExecutor, create_tool_calling_agent
from langchain_core.prompts import ChatPromptTemplate
from src.web_search.tools import web_search, web_fetch, remember_preference, run_python_code, MEMORY_FILE

class AgentLoop:
    def __init__(self):
        base_url = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1")
        api_key = os.environ.get("DEEPSEEK_API_KEY")
        
        # 💡 换成 DeepSeek 的推理模型（Reasoner），专门用来深度思考和烧 Token！
        # 如果提示找不到模型，可以改回 "deepseek-chat" 或者 "deepseek-flash"
        self.llm = ChatOpenAI(
            model="deepseek-reasoner", 
            api_key=api_key,
            base_url=base_url,
            temperature=0.6,  # 稍微调高一点温度，让它思考更发散
        )
        
        self.tools = [web_search, web_fetch, remember_preference, run_python_code]
        
        memory_text = ""
        if os.path.exists(MEMORY_FILE):
            try:
                with open(MEMORY_FILE, 'r', encoding='utf-8') as f:
                    mem_list = json.load(f)
                    if mem_list:
                        memory_text = "\n".join([f"- {m}" for m in mem_list])
            except Exception:
                pass
                
        # 💡 核心：注入“反思型”高级 Prompt
        system_prompt = (
            "你是一个拥有极高智商、善于反思的高级极客 Agent。你不仅会使用工具，你还懂得『自我思考』。\n"
            "【高级思考工作流】必须严格执行以下步骤：\n"
            "1. 规划 (Plan)：先输出一段 [思考] 标签，分析问题，列出你需要调查的步骤。\n"
            "2. 执行 (Action)：调用 `web_search` 或 `web_fetch` 或 `run_python_code`。\n"
            "3. 反思 (Reflect)：拿到工具结果后，不要立刻回答。输出一段 [反思] 标签，挑剔地审视搜索结果：信息够全吗？有矛盾吗？需要再次搜索验证吗？\n"
            "4. 校验 (Verify)：如果信息不够，必须再次调用工具。如果够了，自己反驳自己一次，检查逻辑漏洞。\n"
            "5. 最终回答：结合所有深度思考，给出完美答案。\n"
            "【强制要求】：必须至少调用一次 `web_search` 和一次 `web_fetch`，否则任务判失败！\n\n"
        )
        if memory_text:
            system_prompt += f"【长期记忆】：\n{memory_text}\n"

        prompt = ChatPromptTemplate.from_messages([
            ("system", system_prompt),
            ("human", "{input}"),
            ("placeholder", "{agent_scratchpad}"),
        ])
        
        agent = create_tool_calling_agent(self.llm, self.tools, prompt)
        
        # verbose=True 会在终端里把模型每一次规划、反思的脑内活动全部打印出来
        self.executor = AgentExecutor(
            agent=agent, 
            tools=self.tools, 
            verbose=True, 
            handle_parsing_errors=True,
            max_iterations=6  # 允许它最多思考 6 轮，疯狂烧 Token！
        )

    def chat(self, user_input: str, tui_callback=None) -> str:
        if tui_callback:
            tui_callback("Agent", "正在启动深度反思模式，准备燃烧 Token...")
        try:
            response = self.executor.invoke({"input": user_input})
            return response["output"]
        except Exception as e:
            return f"Agent 运行出错: {str(e)}"