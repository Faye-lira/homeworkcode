#!/usr/bin/env python3

import sys
import os

# 确保能找到 src 模块
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from dotenv import load_dotenv
load_dotenv()

from src.tui.app import main

if __name__ == "__main__":
    main()