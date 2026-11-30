import sys
import os
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

import streamlit as st
from dotenv import load_dotenv
load_dotenv()

from src.agent.loop import AgentLoop

# ================= 页面基础配置 =================
st.set_page_config(page_title="🌸 少女心 Agent 助手", page_icon="🎀", layout="centered")

# ================= 注入自定义 CSS (少女风) =================
custom_css = """
<style>
    /* 全局背景色：樱花粉 */
    .stApp {
        background-color: #FFF0F5;
        font-family: 'Comic Sans MS', 'Microsoft YaHei', sans-serif;
    }
    /* 聊天输入框美化 */
    .stChatInput {
        background-color: #FFE4E1 !important;
        border-radius: 20px !important;
        border: 2px solid #FFB6C1 !important;
    }
    /* 聊天气泡美化 */
    .stChatMessage {
        background-color: #FFFFFF !important;
        border-radius: 20px !important;
        box-shadow: 0 4px 8px rgba(255, 182, 193, 0.3) !important;
        padding: 15px !important;
        margin-bottom: 15px !important;
        border-left: 5px solid #FF69B4 !important;
    }
    /* 标题字体 */
    h1 {
        color: #FF69B4 !important;
        text-shadow: 1px 1px 2px #FFC0CB;
    }
</style>
"""
st.markdown(custom_css, unsafe_allow_html=True)

# ================= 页面头部 =================
st.markdown("<h1 style='text-align: center;'>🎀 您的专属少女心 Agent 🎀</h1>", unsafe_allow_html=True)
st.markdown("<p style='text-align: center; color: #FF69B4;'>✨ 支持多引擎搜索与网页抓取 ✨</p>", unsafe_allow_html=True)

# ================= 初始化 Agent =================
if "agent" not in st.session_state:
    st.session_state.agent = AgentLoop()
if "messages" not in st.session_state:
    st.session_state.messages = []

# ================= 渲染历史记录 =================
for msg in st.session_state.messages:
    with st.chat_message(msg["role"]):
        st.markdown(msg["content"])

# ================= 接收用户输入 =================
if prompt := st.chat_input("小主，请问今天想查点什么呀？(๑•̀ㅂ•́)و✧"):
    # 1. 显示用户消息
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    # 2. 显示助手回答（带思考过程）
    with st.chat_message("assistant"):
        # 用于在网页端展示思考状态
        with st.status("🎀 小助理正在努力思考中...", expanded=True) as status:
            tool_used = []
            
            # 网页端的回调（仅用于网页展示，不影响终端打印）
            def web_callback(name, msg):
                tool_used.append(f"- 🛠️ 执行工具 `{name}`: {msg}")
                st.write(f"🌸 {name}：{msg}")

            try:
                # 调用你的后端 Agent
                reply = st.session_state.agent.chat(prompt, tui_callback=web_callback)
                status.update(label="✨ 思考完成！", state="complete", expanded=False)
            except Exception as e:
                reply = f"呜呜呜，出错了：{e}"
                status.update(label="❌ 出错了", state="error", expanded=True)

        st.markdown(reply)
        st.session_state.messages.append({"role": "assistant", "content": reply})