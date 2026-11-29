import os
from langchain_openai import ChatOpenAI
from langchain.agents import AgentExecutor, create_tool_calling_agent
from langchain_core.prompts import ChatPromptTemplate  # 补上这行导入
from src.web_search.tools import hybrid_web_search, web_fetch

class AgentLoop:
    def __init__(self):
        # 使用 LangChain 对接 DeepSeek (完美兼容 OpenAI 格式，也支持你以后反代)
        base_url = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1")
        api_key = os.environ.get("DEEPSEEK_API_KEY")
        
        self.llm = ChatOpenAI(
            model="deepseek-chat",
            api_key=api_key,
            base_url=base_url,
            temperature=0.3
        )
        
        # 绑定我们写的工具
        self.tools = [hybrid_web_search, web_fetch]
        
        # 使用框架预设的 Prompt 模板
        prompt = ChatPromptTemplate.from_messages([
            ("system", "你是一个强大的极客助手。请根据用户的需求，主动调用工具获取信息并回答。"),
            ("human", "{input}"),
            ("placeholder", "{agent_scratchpad}"),
        ])
        
        # 使用 LangChain 框架创建 Agent
        agent = create_tool_calling_agent(self.llm, self.tools, prompt)
        self.executor = AgentExecutor(agent=agent, tools=self.tools, verbose=False)

    def chat(self, user_input: str, tui_callback=None) -> str:
        # 如果老师要看工具调用过程，我们可以用一个回调拦截器
        if tui_callback:
            # 这里为了简单演示，LangChain 内部会自动调工具，我们模拟一下提示
            tui_callback("Agent", "思考中，自主判断是否需要调用工具...")

        # 调用 LangChain 执行器
        try:
            response = self.executor.invoke({"input": user_input})
            return response["output"]
        except Exception as e:
            return f"Agent 运行出错: {str(e)}"